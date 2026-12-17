"""Cheaper GPU synthesis tiers for the own-flow (non-game-vector) path (classic/source/canvas_live.h cv_gov_tier).

LITE  (tier 1): front_q (box8..hud_anchor) + RIFE encode + block0 + block1 + texture_fields, then coarse symmetric
                Cauchy pyramid LK (60x34 -> 120x68 -> 240x135) fused by photometric trust with RIFE on 480x270,
                1 fine symmetric LK step (lk_features + lk_step1 + trust mix), OOB-damped mask, depth_near,
                tr_gather_fast (1080p bilinear + stationary %owners + hud.x, no JBU / zero_q), retain_b.
CHEAP (tier 2): front_q (box8..hud_anchor) + pure symmetric Cauchy pyramid LK (30x17 5-cand pan/prev seed -> 60x34 ->
                120x68 smooth carrier -> 240x135) + 480x270 carrier trust mix + OOB-guarded mask, depth_near,
                tr_gather_fast, retain_b (zero RIFE dispatches, zero 480p LK dispatches).

All scratch buffers reuse dead work-region bytes in [0 .. CV_WEIGHT_OFFSET) with 0 B extra DirectMemory / FlexibleMemory.
"""
from emit import f, QW, QH, QN, FULL_W, FULL_H, q_sample, q_flow

PASSES = (
    'tr_pyr_feat',
    'tr_seed30',
    'tr_seed60',
    'tr_lk_pyr',
    'tr_copy_pyr',
    'tr_box_pyr',
    'tr_up_pyr',
    'tr_adv_lvl',
    'tr_up240_q',
    'tr_lite_base',
    'tr_pair_cost',
    'tr_mix_mask',
    'tr_gather_fast',
)

PYR_TOTAL_PX = 43110   # 240*135 (0) + 120*68 (32400) + 60*34 (40560) + 30*17 (42600)

# Descriptor table layout at otable (128 B = 8 x 16 B):
#   otable +   0: oflags  {tier (1=LITE, 2=CHEAP), prev_valid, 0, 0}
#   otable +  16: pyr_img  (517,376 B at         0: 6 x FP16/px [yA, dxA, dyA, yB, dxB, dyB] for 240/120/60/30)
#   otable +  32: pyr_a    (259,200 B at   517,632: (2, 135, 240) FP32 ping-pong A)
#   otable +  48: pyr_b    (259,200 B at   776,960: (2, 135, 240) FP32 ping-pong B)
#   otable +  64: pyr_c    (259,200 B at 1,036,288: (2, 135, 240) FP32 box3 smoothed field)
#   otable +  80: pyr_lvl  (     16 B at 1,295,616: active pyramid level index {0:30x17, 1:60x34, 2:120x68, 3:240x135})
#   otable +  96: pyr_car  ( 65,280 B at 3,369,728: (2, 68, 120) FP32 smooth 120x68 carrier)
#   otable + 112: pyr_prev (  4,080 B at 10,782,464: persistent (2, 17, 30) FP32 previous-frame coarse seed)
TR_VBUF_SPEC = (
    ('pyr_img',  0,          517376, False),
    ('pyr_a',    517632,     259200, False),
    ('pyr_b',    776960,     259200, False),
    ('pyr_c',    1036288,    259200, False),
    ('pyr_lvl',  1295616,        16, False),
    ('pyr_car',  3369728,     65280, False),
    ('pyr_prev', 10782464,     4080, True),
)

TR_USES = {
    'tr_pyr_feat':    ('a4', 'b4', 'reset_flag', 'tr:pyr_img'),
    'tr_seed30':      ('reset_flag', 'tr:pyr_img', 'tr:pyr_prev', 'tr:pyr_a', 'tr:pyr_lvl'),
    'tr_seed60':      ('flowtex', 'reset_flag', 'tr:pyr_a', 'tr:pyr_lvl'),
    'tr_lk_pyr':      ('reset_flag', 'tr:pyr_lvl', 'tr:pyr_img', 'tr:pyr_a', 'tr:pyr_b'),
    'tr_copy_pyr':    ('reset_flag', 'tr:pyr_b', 'tr:pyr_a'),
    'tr_box_pyr':     ('reset_flag', 'tr:pyr_lvl', 'tr:pyr_b', 'tr:pyr_c', 'tr:pyr_car', 'tr:pyr_prev'),
    'tr_up_pyr':      ('reset_flag', 'tr:pyr_lvl', 'tr:pyr_c', 'tr:pyr_a'),
    'tr_adv_lvl':     ('reset_flag', 'tr:pyr_lvl'),
    'tr_up240_q':     ('reset_flag', 'tr:pyr_c', 'tr:pyr_car', 'half1', 'half2', 'zero_cost4'),
    'tr_lite_base':   ('flowtex', 'reset_flag', 'half1', 'lk_confidence', 'zero_cost4', 'half0'),
    'tr_pair_cost':   ('a4', 'b4', 'reset_flag', 'half1', 'zero_cost4', 'lk_costs'),
    'tr_mix_mask':    ('masktex', 'reset_flag', 'lk_confidence', 'half1', 'zero_cost4', 'corrected_flow', 'zero_weight',
                       'a4', 'b4', 'protect4', 'still_history4'),
    'tr_gather_fast': ('corrected_flow', 'zero_weight', 'protect4', 'reset_flag'),
}

DECLS = """declare i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32>,i32,i32,i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.i32(i32,<4 x i32>,i32,i32,i32 immarg)
"""


def _oflags(k, s):
    fl = k.desc(s['otable'])
    return (k.v(f'extractelement <4 x i32> {fl},i32 0'),
            k.v(f'extractelement <4 x i32> {fl},i32 1'))


def _odesc(k, s, name):
    j = [n for n, _, _, _ in TR_VBUF_SPEC].index(name)
    return k.desc(s['otable'] + 16 * (1 + j))


def _ld16f(k, d, idx):
    off = k.op('shl', idx, 1)
    bits = k.v(f'call i16 @llvm.amdgcn.raw.buffer.load.i16(<4 x i32> {d},i32 {off},i32 0,i32 0)')
    return k.cast('fpext', k.cast('bitcast', bits, 'i16', 'half'), 'half', 'float')


def _st16f(k, d, idx, val):
    off = k.op('shl', idx, 1)
    bits = k.cast('bitcast', k.cast('fptrunc', val, 'float', 'half'), 'half', 'i16')
    k.e(f'  call void @llvm.amdgcn.raw.buffer.store.i16(i16 {bits},<4 x i32> {d},i32 {off},i32 0,i32 0)')


# lowbit (graph.LOWBIT): zero_cost4 is UNORM8 there and cannot hold the base_q flow; base_q gets its own FP16 V#
# (TR_LOWBIT_BASE_Q, appended to TR_VBUF_SPEC by build.py) at the same element index
TR_LOWBIT_BASE_Q = ('base_q', 0, QN * 4 * 2, False)
TR_LOWBIT_USES = ('tr_up240_q', 'tr_lite_base', 'tr_pair_cost', 'tr_mix_mask')


def _lowbit(k):
    return k.buffers['zero_cost4'].itemsize == 1


def _bq_ld(k, s, idx):
    return _ld16f(k, _odesc(k, s, 'base_q'), idx) if _lowbit(k) else k.read('zero_cost4', idx)


def _bq_st(k, s, idx, val):
    if _lowbit(k):
        _st16f(k, _odesc(k, s, 'base_q'), idx, val)
    else:
        k.store('zero_cost4', idx, val)


def _ld32f(k, d, idx):
    return k.v(f'call float @llvm.amdgcn.raw.buffer.load.f32(<4 x i32> {d},i32 {k.op("shl", idx, 2)},i32 0,i32 0)')


def _st32f(k, d, idx, val):
    k.e(f'  call void @llvm.amdgcn.raw.buffer.store.f32(float {val},<4 x i32> {d},i32 {k.op("shl", idx, 2)},i32 0,i32 0)')


def _ld_lvl(k, s, max_l=3):
    k.decls = DECLS
    d = _odesc(k, s, 'pyr_lvl')
    raw = k.v(f'call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> {d},i32 0,i32 0,i32 0)')
    return k.clip(raw, 0, max_l)


def _st_lvl(k, s, val):
    k.decls = DECLS
    d = _odesc(k, s, 'pyr_lvl')
    k.e(f'  call void @llvm.amdgcn.raw.buffer.store.i32(i32 {val},<4 x i32> {d},i32 0,i32 0,i32 0)')


def _lvl_dims(k, lvl):
    """Map clamped lvl in {0:30x17, 1:60x34, 2:120x68, 3:240x135} -> (wl, hl, nl, pbase)."""
    l0 = k.compare('eq', lvl, 0)
    l1 = k.compare('eq', lvl, 1)
    l2 = k.compare('eq', lvl, 2)
    wl = k.sel(l0, 30, k.sel(l1, 60, k.sel(l2, 120, 240, 'i32'), 'i32'), 'i32')
    hl = k.sel(l0, 17, k.sel(l1, 34, k.sel(l2, 68, 135, 'i32'), 'i32'), 'i32')
    nl = k.sel(l0, 510, k.sel(l1, 2040, k.sel(l2, 8160, 32400, 'i32'), 'i32'), 'i32')
    pb = k.sel(l0, 42600, k.sel(l1, 40560, k.sel(l2, 32400, 0, 'i32'), 'i32'), 'i32')
    return k.clip(wl, 30, 240), k.clip(hl, 17, 135), nl, pb


def _half_round(k, val):
    return k.cast('fpext', k.cast('fptrunc', val, 'float', 'half'), 'half', 'float')


def tr_pyr_feat(k, s):
    """Build [yA, dxA, dyA, yB, dxB, dyB] FP16 for 240x135, 120x68, 60x34, 30x17 directly from T# a4, b4."""
    pid, _, _ = k.init(PYR_TOTAL_PX, 1, 1, 'reset_flag')
    img_d = _odesc(k, s, 'pyr_img')
    is_l0 = k.compare('ult', pid, 32400)
    is_l1 = k.compare('ult', pid, 40560)
    is_l2 = k.compare('ult', pid, 42600)
    base = k.sel(is_l0, 0, k.sel(is_l1, 32400, k.sel(is_l2, 40560, 42600, 'i32'), 'i32'), 'i32')
    wl = k.clip(k.sel(is_l0, 240, k.sel(is_l1, 120, k.sel(is_l2, 60, 30, 'i32'), 'i32'), 'i32'), 30, 240)
    hl = k.clip(k.sel(is_l0, 135, k.sel(is_l1, 68, k.sel(is_l2, 34, 17, 'i32'), 'i32'), 'i32'), 17, 135)
    inv_w = k.sel(is_l0, f(1 / 240), k.sel(is_l1, f(1 / 120), k.sel(is_l2, f(1 / 60), f(1 / 30))))
    inv_h = k.sel(is_l0, f(1 / 135), k.sel(is_l1, f(1 / 68), k.sel(is_l2, f(1 / 34), f(1 / 17))))
    loc = k.op('sub', pid, base)
    x, y = k.op('urem', loc, wl), k.op('udiv', loc, wl)
    wm1, hm1 = k.op('sub', wl, 1), k.op('sub', hl, 1)
    xs = [x, k.clip(k.op('add', x, 1), 0, wm1), k.clip(k.op('sub', x, 1), 0, wm1), x, x]
    ys = [y, y, y, k.clip(k.op('add', y, 1), 0, hm1), k.clip(k.op('sub', y, 1), 0, hm1)]

    def tap_body(t_idx, acc):
        px = k.sel(k.compare('eq', t_idx, 0), xs[0],
             k.sel(k.compare('eq', t_idx, 1), xs[1],
             k.sel(k.compare('eq', t_idx, 2), xs[2],
             k.sel(k.compare('eq', t_idx, 3), xs[3], xs[4], 'i32'), 'i32'), 'i32'), 'i32')
        py = k.sel(k.compare('eq', t_idx, 0), ys[0],
             k.sel(k.compare('eq', t_idx, 1), ys[1],
             k.sel(k.compare('eq', t_idx, 2), ys[2],
             k.sel(k.compare('eq', t_idx, 3), ys[3], ys[4], 'i32'), 'i32'), 'i32'), 'i32')
        u = k.fm(k.fa(k.cf(px), f(.5)), inv_w)
        v = k.fm(k.fa(k.cf(py), f(.5)), inv_h)
        ca = k.tex('a4', u, v, True, 7)
        cb = k.tex('b4', u, v, True, 7)
        ya = _half_round(k, k.gray([k.channel(ca, j) for j in range(3)]))
        yb = _half_round(k, k.gray([k.channel(cb, j) for j in range(3)]))
        t0 = k.compare('eq', t_idx, 0)
        t1 = k.compare('eq', t_idx, 1)
        t2 = k.compare('eq', t_idx, 2)
        t3 = k.compare('eq', t_idx, 3)
        t4 = k.compare('eq', t_idx, 4)
        s_dx = k.sel(t1, f(.5), k.sel(t2, f(-.5), f(0)))
        s_dy = k.sel(t3, f(.5), k.sel(t4, f(-.5), f(0)))
        return [
            k.sel(t0, ya, acc[0]),
            k.fa(acc[1], k.fm(ya, s_dx)),
            k.fa(acc[2], k.fm(ya, s_dy)),
            k.sel(t0, yb, acc[3]),
            k.fa(acc[4], k.fm(yb, s_dx)),
            k.fa(acc[5], k.fm(yb, s_dy)),
        ]

    vals = k.accumulate('pfeat', 5, [f(0)] * 6, tap_body)
    p6 = k.op('mul', pid, 6)
    for c, val in enumerate(vals):
        _st16f(k, img_d, k.op('add', p6, c), val)


def _pyr_bilerp1(k, img_d, pbase, w, h, chan, fx, fy):
    cx = k.clampf(fx, 0, w - 1)
    cy = k.clampf(fy, 0, h - 1)
    xx, yy = k.fn('floor', cx), k.fn('floor', cy)
    tx, ty = k.fs(cx, xx), k.fs(cy, yy)
    x0 = k.clip(k.cast('fptosi', xx, 'float', 'i32'), 0, w - 1)
    y0 = k.clip(k.cast('fptosi', yy, 'float', 'i32'), 0, h - 1)
    x1 = k.clip(k.op('add', x0, 1), 0, w - 1)
    y1 = k.clip(k.op('add', y0, 1), 0, h - 1)

    def tap(px, py):
        p = k.op('add', pbase, k.op('add', k.op('mul', py, w), px))
        return _ld16f(k, img_d, k.op('add', k.op('mul', p, 6), chan))
    return k.lerp(k.lerp(tap(x0, y0), tap(x1, y0), tx),
                  k.lerp(tap(x0, y1), tap(x1, y1), tx), ty)


def tr_seed30(k, s):
    """CHEAP 30x17 coarse seed: looped 5x5 SAD over (0,0), (-1,0), (-0.5,0), (+0.5,0), (+1,0), pyr_prev; lvl=0."""
    W0, H0, N0, PBASE = 30, 17, 510, 42600
    pid, x, y = k.init(W0, H0, 1, 'reset_flag')
    _, prev_ok = _oflags(k, s)
    img_d = _odesc(k, s, 'pyr_img')
    prev_d = _odesc(k, s, 'pyr_prev')
    out_d = _odesc(k, s, 'pyr_a')
    has_prev = k.compare('ne', prev_ok, 0)
    px_prev = k.sel(has_prev, _ld32f(k, prev_d, pid), f(0))
    py_prev = k.sel(has_prev, _ld32f(k, prev_d, k.op('add', pid, N0)), f(0))
    ncands = k.sel(has_prev, 6, 5, 'i32')

    def cand_body(ci, best):
        c1 = k.compare('eq', ci, 1)
        c2 = k.compare('eq', ci, 2)
        c3 = k.compare('eq', ci, 3)
        c4 = k.compare('eq', ci, 4)
        c5 = k.compare('eq', ci, 5)
        cdx = k.sel(c1, f(-1), k.sel(c2, f(-.5), k.sel(c3, f(.5), k.sel(c4, f(1), k.sel(c5, px_prev, f(0))))))
        cdy = k.sel(c5, py_prev, f(0))

        def win_body(j, acc):
            ox = k.op('sub', k.op('urem', j, 5), 2)
            oy = k.op('sub', k.op('udiv', j, 5), 2)
            xx, yy = k.op('add', x, ox), k.op('add', y, oy)
            inside = k.op('and', k.compare('ult', xx, W0), k.compare('ult', yy, H0), 'i1')
            fx_c = k.cf(k.clip(xx, 0, W0 - 1))
            fy_c = k.cf(k.clip(yy, 0, H0 - 1))
            ya = _pyr_bilerp1(k, img_d, PBASE, W0, H0, 0, k.fs(fx_c, cdx), k.fs(fy_c, cdy))
            yb = _pyr_bilerp1(k, img_d, PBASE, W0, H0, 3, k.fa(fx_c, cdx), k.fa(fy_c, cdy))
            d = k.fn('fabs', k.fs(ya, yb))
            return [k.fa(acc[0], k.sel(inside, d, f(0))), k.fa(acc[1], k.sel(inside, f(1), f(0)))]

        k.blocks = getattr(k, 'blocks', 0) + 1
        s_sum, s_cnt = k.accumulate('s30w', 25, [f(0), f(0)], win_body)
        cnt = k.v(f'call float @llvm.maxnum.f32(float {s_cnt},float {f(1)})')
        bias = k.sel(k.compare('eq', ci, 0), f(0), f(.002))
        cc = k.fa(k.fm(s_sum, k.fn('amdgcn.rcp', cnt)), bias)
        bt = k.compare('olt', cc, best[0], 'float')
        return [k.sel(bt, cc, best[0]), k.sel(bt, cdx, best[1]), k.sel(bt, cdy, best[2])]

    _, bx, by = k.accumulate('s30c', ncands, [f(1e9), f(0), f(0)], cand_body)
    _st32f(k, out_d, pid, bx)
    _st32f(k, out_d, k.op('add', pid, N0), by)
    is0 = k.compare('eq', pid, 0)
    k.e(f'  br i1 {is0},label %lvl0,label %exit')
    k.e('lvl0:')
    _st_lvl(k, s, 0)


def tr_seed60(k, s):
    """LITE 60x34 coarse seed from RIFE block1 flowtex (256x128); sets pyr_lvl = 1."""
    W1, H1, N1 = 60, 34, 2040
    pid, x, y = k.init(W1, H1, 1, 'reset_flag')
    out_d = _odesc(k, s, 'pyr_a')
    u = k.fm(k.fa(k.cf(x), f(.5)), f(1 / W1))
    v = k.fm(k.fa(k.cf(y), f(.5)), f(1 / H1))
    fl = k.tex('flow', u, v, True)
    d0 = k.fm(k.channel(fl, 0), f(W1 / 256))
    d1 = k.fm(k.channel(fl, 1), f(H1 / 128))
    d2 = k.fm(k.channel(fl, 2), f(W1 / 256))
    d3 = k.fm(k.channel(fl, 3), f(H1 / 128))
    _st32f(k, out_d, pid, k.fm(k.fs(d2, d0), f(.5)))
    _st32f(k, out_d, k.op('add', pid, N1), k.fm(k.fs(d3, d1), f(.5)))
    is0 = k.compare('eq', pid, 0)
    k.e(f'  br i1 {is0},label %lvl1,label %exit')
    k.e('lvl1:')
    _st_lvl(k, s, 1)


def tr_lk_pyr(k, s):
    """Shared 8x8 tile + 12x12 LDS halo symmetric Cauchy LK step (pyr_a -> pyr_b) at active pyr_lvl in {0..3}."""
    k.lds = True
    k.lds_floats = 6 * 144
    k.gx, k.gy = 30, 17
    reset = k.read('reset_flag', 0)
    good = k.compare('oeq', reset, f(0), 'float')
    k.e(f'  br i1 {good},label %chk_tile,label %exit')
    k.e('chk_tile:')
    lvl = _ld_lvl(k, s, 3)
    wl, hl, nl, pbase = _lvl_dims(k, lvl)
    wm1, hm1 = k.op('sub', wl, 1), k.op('sub', hl, 1)
    bx = k.op('shl', '%gx', 3)
    by = k.op('shl', '%gy', 3)
    tile_ok = k.op('and', k.compare('ult', bx, wl), k.compare('ult', by, hl), 'i1')
    k.e(f'  br i1 {tile_ok},label %work,label %exit')
    k.e('work:')
    tier, _ = _oflags(k, s)
    max_s = k.sel(k.compare('eq', tier, 1), f(.85), k.sel(k.compare('eq', lvl, 0), f(.95), f(.90)))
    neg_s = k.fs(f(0), max_s)
    img_d = _odesc(k, s, 'pyr_img')
    in_d = _odesc(k, s, 'pyr_a')
    out_d = _odesc(k, s, 'pyr_b')
    wl_f, hl_f = k.cf(wm1), k.cf(hm1)

    def bilerp3(base_ch, fx, fy):
        cx = k.v(f'call float @llvm.minnum.f32(float {k.v(f"call float @llvm.maxnum.f32(float {fx},float {f(0)})")},float {wl_f})')
        cy = k.v(f'call float @llvm.minnum.f32(float {k.v(f"call float @llvm.maxnum.f32(float {fy},float {f(0)})")},float {hl_f})')
        xx, yy = k.fn('floor', cx), k.fn('floor', cy)
        tx, ty = k.fs(cx, xx), k.fs(cy, yy)
        x0 = k.clip(k.cast('fptosi', xx, 'float', 'i32'), 0, wm1)
        y0 = k.clip(k.cast('fptosi', yy, 'float', 'i32'), 0, hm1)
        x1 = k.clip(k.op('add', x0, 1), 0, wm1)
        y1 = k.clip(k.op('add', y0, 1), 0, hm1)
        p00 = k.op('mul', k.op('add', pbase, k.op('add', k.op('mul', y0, wl), x0)), 6)
        p10 = k.op('mul', k.op('add', pbase, k.op('add', k.op('mul', y0, wl), x1)), 6)
        p01 = k.op('mul', k.op('add', pbase, k.op('add', k.op('mul', y1, wl), x0)), 6)
        p11 = k.op('mul', k.op('add', pbase, k.op('add', k.op('mul', y1, wl), x1)), 6)
        out = []
        for c in range(3):
            ch = k.op('add', base_ch, c) if isinstance(base_ch, str) else (base_ch + c)
            v00 = _ld16f(k, img_d, k.op('add', p00, ch))
            v10 = _ld16f(k, img_d, k.op('add', p10, ch))
            v01 = _ld16f(k, img_d, k.op('add', p01, ch))
            v11 = _ld16f(k, img_d, k.op('add', p11, ch))
            out.append(k.lerp(k.lerp(v00, v10, tx), k.lerp(v01, v11, tx), ty))
        return out

    def halo_body(chunk, a):
        i = k.op('add', '%tid', k.op('shl', chunk, 6))
        ok = k.compare('ult', i, 144)
        k.blocks = getattr(k, 'blocks', 0) + 1
        k.e(f'  br i1 {ok},label %h_in,label %h_done')
        k.e('h_in:')
        rx = k.op('add', bx, k.op('sub', k.op('urem', i, 12), 2))
        ry = k.op('add', by, k.op('sub', k.op('udiv', i, 12), 2))
        x = k.clip(rx, 0, wm1)
        y = k.clip(ry, 0, hm1)
        pos = k.op('add', k.op('mul', y, wl), x)
        fx = _ld32f(k, in_d, pos)
        fy = _ld32f(k, in_d, k.op('add', pos, nl))
        xf, yf = k.cf(x), k.cf(y)
        wa = bilerp3(0, k.fs(xf, fx), k.fs(yf, fy))
        wb = bilerp3(3, k.fa(xf, fx), k.fa(yf, fy))
        ix = k.fa(wa[1], wb[1])
        iy = k.fa(wa[2], wb[2])
        e = k.fs(wb[0], wa[0])
        valid = k.op('and', k.compare('ult', rx, wl), k.compare('ult', ry, hl), 'i1')
        q = k.fm(e, f(1 / .03))
        w = k.fn('amdgcn.rcp', k.fa(f(1), k.fm(q, q)))
        w = k.v(f'call float @llvm.maxnum.f32(float {w},float {f(.2)})')
        terms = [k.fm(w, k.fm(ix, ix)), k.fm(w, k.fm(ix, iy)), k.fm(w, k.fm(iy, iy)),
                 k.fm(w, k.fm(ix, e)), k.fm(w, k.fm(iy, e)), w]
        for c, term in enumerate(terms):
            k.lds_store(k.op('add', i, 144 * c), k.sel(valid, term, f(0)))
        k.e('  br label %h_done')
        k.e('h_done:')
        return a

    k.accumulate('halo_ld', 3, [], halo_body)
    k.barrier()
    lx = k.op('and', '%tid', 7)
    ly = k.op('lshr', '%tid', 3)
    x = k.op('add', bx, lx)
    y = k.op('add', by, ly)
    bound = k.op('and', k.compare('ult', x, wl), k.compare('ult', y, hl), 'i1')
    k.e(f'  br i1 {bound},label %solve,label %exit')
    k.e('solve:')

    def sums_body(j, acc):
        loc = k.op('add', k.op('add', lx, k.op('urem', j, 5)),
                   k.op('mul', k.op('add', ly, k.op('udiv', j, 5)), 12))
        return [k.fa(acc[c], k.lds_load(k.op('add', loc, 144 * c))) for c in range(6)]

    sums = k.accumulate('norm5', 25, [f(0)] * 6, sums_body)
    inv = k.fn('amdgcn.rcp', k.v(f'call float @llvm.maxnum.f32(float {sums[5]},float {f(1e-6)})'))
    xx, xy, yy, ex, ey = [k.fm(v, inv) for v in sums[:5]]
    xx, yy = k.fa(xx, f(8e-5)), k.fa(yy, f(8e-5))
    det = k.v(f'call float @llvm.maxnum.f32(float {k.fs(k.fm(xx, yy), k.fm(xy, xy))},float {f(1e-8)})')
    r = k.fn('amdgcn.rcp', det)
    raw_dx = k.fm(k.fs(k.fm(yy, ex), k.fm(xy, ey)), r)
    raw_dy = k.fm(k.fs(k.fm(xx, ey), k.fm(xy, ex)), r)
    dx = k.v(f'call float @llvm.minnum.f32(float {k.v(f"call float @llvm.maxnum.f32(float {raw_dx},float {neg_s})")},float {max_s})')
    dy = k.v(f'call float @llvm.minnum.f32(float {k.v(f"call float @llvm.maxnum.f32(float {raw_dy},float {neg_s})")},float {max_s})')
    pos = k.op('add', k.op('mul', y, wl), x)
    _st32f(k, out_d, pos, k.fs(_ld32f(k, in_d, pos), dx))
    _st32f(k, out_d, k.op('add', pos, nl), k.fs(_ld32f(k, in_d, k.op('add', pos, nl)), dy))


def tr_copy_pyr(k, s):
    """Copy pyr_b -> pyr_a across the max pyramid buffer (2 * 240 * 135 = 64,800 floats)."""
    idx, _, _ = k.init(2 * 240 * 135, 1, 1, 'reset_flag')
    _st32f(k, _odesc(k, s, 'pyr_a'), idx, _ld32f(k, _odesc(k, s, 'pyr_b'), idx))


def _box3_dyn(k, d, x, y, wl, hl, nl):
    wm1, hm1 = k.op('sub', wl, 1), k.op('sub', hl, 1)

    def body(j, acc):
        xx = k.op('add', x, k.op('sub', k.op('urem', j, 3), 1))
        yy = k.op('add', y, k.op('sub', k.op('udiv', j, 3), 1))
        ok = k.op('and', k.compare('ult', xx, wl), k.compare('ult', yy, hl), 'i1')
        p = k.op('add', k.op('mul', k.clip(yy, 0, hm1), wl), k.clip(xx, 0, wm1))
        vx = k.sel(ok, _ld32f(k, d, p), f(0))
        vy = k.sel(ok, _ld32f(k, d, k.op('add', p, nl)), f(0))
        return [k.fa(acc[0], vx), k.fa(acc[1], vy), k.fa(acc[2], k.sel(ok, f(1), f(0)))]

    k.n += 1
    sx, sy, cnt = k.accumulate(f'bx3_{k.n}', 9, [f(0), f(0), f(0)], body)
    inv = k.fn('amdgcn.rcp', cnt)
    return k.fm(sx, inv), k.fm(sy, inv)


def tr_box_pyr(k, s):
    """box3(pyr_b) -> pyr_c at active pyr_lvl; also saves pyr_car at lvl==2 and pyr_prev at lvl==3."""
    pid, _, _ = k.init(32400, 1, 1, 'reset_flag')
    lvl = _ld_lvl(k, s, 3)
    wl, hl, nl, _ = _lvl_dims(k, lvl)
    in_lvl = k.compare('ult', pid, nl)
    k.e(f'  br i1 {in_lvl},label %bwork,label %exit')
    k.e('bwork:')
    x, y = k.op('urem', pid, wl), k.op('udiv', pid, wl)
    src_d, dst_d = _odesc(k, s, 'pyr_b'), _odesc(k, s, 'pyr_c')
    bx, by = _box3_dyn(k, src_d, x, y, wl, hl, nl)
    _st32f(k, dst_d, pid, bx)
    _st32f(k, dst_d, k.op('add', pid, nl), by)
    is_l2 = k.compare('eq', lvl, 2)
    k.e(f'  br i1 {is_l2},label %save_car,label %chk_l3')
    k.e('save_car:')
    car_d = _odesc(k, s, 'pyr_car')
    _st32f(k, car_d, pid, bx)
    _st32f(k, car_d, k.op('add', pid, 8160), by)
    k.e('  br label %exit')
    k.e('chk_l3:')
    save_p = k.op('and', k.compare('eq', lvl, 3), k.compare('ult', pid, 510), 'i1')
    k.e(f'  br i1 {save_p},label %save_prev,label %exit')
    k.e('save_prev:')
    prev_d = _odesc(k, s, 'pyr_prev')
    px, py = k.op('urem', pid, 30), k.op('udiv', pid, 30)
    cx = k.clip(k.op('add', k.op('shl', px, 3), 4), 0, 239)
    cy = k.clip(k.op('udiv', k.op('add', k.op('mul', py, 270), 135), 34), 0, 134)
    svx, svy = _box3_dyn(k, src_d, cx, cy, 240, 135, 32400)
    _st32f(k, prev_d, pid, k.fm(svx, f(30 / 240)))
    _st32f(k, prev_d, k.op('add', pid, 510), k.fm(svy, f(17 / 135)))


def tr_up_pyr(k, s):
    """Bilinear upsample pyr_c (at lvl in {0,1,2}) -> pyr_a (at lvl + 1)."""
    pid, _, _ = k.init(32400, 1, 1, 'reset_flag')
    lvl = _ld_lvl(k, s, 2)
    wp, hp, np_, _ = _lvl_dims(k, lvl)
    wn, hn, nn, _ = _lvl_dims(k, k.op('add', lvl, 1))
    in_n = k.compare('ult', pid, nn)
    k.e(f'  br i1 {in_n},label %uwork,label %exit')
    k.e('uwork:')
    x, y = k.op('urem', pid, wn), k.op('udiv', pid, wn)
    l0 = k.compare('eq', lvl, 0)
    l1 = k.compare('eq', lvl, 1)
    # Exact ratios: 0->1: (30/60=0.5, 17/34=0.5), 1->2: (60/120=0.5, 34/68=0.5), 2->3: (120/240=0.5, 68/135)
    inv_sy = k.sel(k.op('or', l0, l1, 'i1'), f(.5), f(68 / 135))
    sc_y = k.sel(k.op('or', l0, l1, 'i1'), f(2.0), f(135 / 68))
    sx = k.fs(k.fm(k.fa(k.cf(x), f(.5)), f(.5)), f(.5))
    sy = k.fs(k.fm(k.fa(k.cf(y), f(.5)), inv_sy), f(.5))
    wpm1, hpm1 = k.op('sub', wp, 1), k.op('sub', hp, 1)
    cx = k.v(f'call float @llvm.minnum.f32(float {k.v(f"call float @llvm.maxnum.f32(float {sx},float {f(0)})")},float {k.cf(wpm1)})')
    cy = k.v(f'call float @llvm.minnum.f32(float {k.v(f"call float @llvm.maxnum.f32(float {sy},float {f(0)})")},float {k.cf(hpm1)})')
    xx, yy = k.fn('floor', cx), k.fn('floor', cy)
    tx, ty = k.fs(cx, xx), k.fs(cy, yy)
    x0 = k.clip(k.cast('fptosi', xx, 'float', 'i32'), 0, wpm1)
    y0 = k.clip(k.cast('fptosi', yy, 'float', 'i32'), 0, hpm1)
    x1 = k.clip(k.op('add', x0, 1), 0, wpm1)
    y1 = k.clip(k.op('add', y0, 1), 0, hpm1)
    src_d, dst_d = _odesc(k, s, 'pyr_c'), _odesc(k, s, 'pyr_a')

    def tap(px, py):
        p = k.op('add', k.op('mul', py, wp), px)
        return _ld32f(k, src_d, p), _ld32f(k, src_d, k.op('add', p, np_))

    v00, v10, v01, v11 = tap(x0, y0), tap(x1, y0), tap(x0, y1), tap(x1, y1)
    ux = k.fm(k.lerp(k.lerp(v00[0], v10[0], tx), k.lerp(v01[0], v11[0], tx), ty), f(2.0))
    uy = k.fm(k.lerp(k.lerp(v00[1], v10[1], tx), k.lerp(v01[1], v11[1], ty), ty), sc_y)
    _st32f(k, dst_d, pid, ux)
    _st32f(k, dst_d, k.op('add', pid, nn), uy)


def tr_adv_lvl(k, s):
    """Single-lane pass between pyramid levels: pyr_lvl += 1."""
    k.init(1, 1, 1, 'reset_flag')
    _st_lvl(k, s, k.op('add', _ld_lvl(k, s, 2), 1))


def _bilerp_const(k, src_d, wp, hp, x, y, wl, hl):
    np_ = wp * hp
    sx = k.fs(k.fm(k.fa(k.cf(x), f(.5)), f(wp / wl)), f(.5))
    sy = k.fs(k.fm(k.fa(k.cf(y), f(.5)), f(hp / hl)), f(.5))
    cx, cy = k.clampf(sx, 0, wp - 1), k.clampf(sy, 0, hp - 1)
    xx, yy = k.fn('floor', cx), k.fn('floor', cy)
    tx, ty = k.fs(cx, xx), k.fs(cy, yy)
    x0 = k.clip(k.cast('fptosi', xx, 'float', 'i32'), 0, wp - 1)
    y0 = k.clip(k.cast('fptosi', yy, 'float', 'i32'), 0, hp - 1)
    x1 = k.clip(k.op('add', x0, 1), 0, wp - 1)
    y1 = k.clip(k.op('add', y0, 1), 0, hp - 1)

    def tap(px, py):
        p = k.op('add', k.op('mul', py, wp), px)
        return _ld32f(k, src_d, p), _ld32f(k, src_d, k.op('add', p, np_))

    v00, v10, v01, v11 = tap(x0, y0), tap(x1, y0), tap(x0, y1), tap(x1, y1)
    ux = k.fm(k.lerp(k.lerp(v00[0], v10[0], tx), k.lerp(v01[0], v11[0], tx), ty), f(wl / wp))
    uy = k.fm(k.lerp(k.lerp(v00[1], v10[1], tx), k.lerp(v01[1], v11[1], ty), ty), f(hl / hp))
    return ux, uy


def tr_up240_q(k, s):
    """Upsample pyr_c (240x135) -> half1 (and half2 on LITE; pyr_car -> base_q in zero_cost4 on CHEAP)."""
    i, x, y = k.init(QW, QH, 1, 'reset_flag')
    tier, _ = _oflags(k, s)
    pyr_d, car_d = _odesc(k, s, 'pyr_c'), _odesc(k, s, 'pyr_car')
    ux, uy = _bilerp_const(k, pyr_d, 240, 135, x, y, QW, QH)
    k.store('half1', i, ux)
    k.store('half1', k.op('add', i, QN), uy)
    is_lite = k.compare('eq', tier, 1)
    k.e(f'  br i1 {is_lite},label %u_lite,label %u_cheap')
    k.e('u_lite:')
    k.store('half2', i, ux)
    k.store('half2', k.op('add', i, QN), uy)
    k.e('  br label %exit')
    k.e('u_cheap:')
    cx, cy = _bilerp_const(k, car_d, 120, 68, x, y, QW, QH)
    for c, val in enumerate([k.fs(f(0), cx), k.fs(f(0), cy), cx, cy]):
        _bq_st(k, s, k.op('add', i, c * QN), val)


def _trust_box3(k, x, y):
    def body(j, acc):
        xx = k.op('add', x, k.op('sub', k.op('urem', j, 3), 1))
        yy = k.op('add', y, k.op('sub', k.op('udiv', j, 3), 1))
        ok = k.op('and', k.compare('ult', xx, QW), k.compare('ult', yy, QH), 'i1')
        p = k.index(0, k.clip(xx, 0, QW - 1), k.clip(yy, 0, QH - 1), QW, QH)
        return [k.fa(acc[0], k.sel(ok, k.read('lk_confidence', p), f(0))),
                k.fa(acc[1], k.sel(ok, f(1), f(0)))]
    s_sum, s_cnt = k.accumulate('tbox3', 9, [f(0), f(0)], body)
    return k.fm(s_sum, k.fn('amdgcn.rcp', s_cnt))


def tr_lite_base(k, s):
    """LITE: base_q = lerp(rife_q, (-half1, +half1), box3(lk_confidence)) -> zero_cost4 + half0."""
    i, x, y = k.init(QW, QH, 1, 'reset_flag')
    t = _trust_box3(k, x, y)
    dx = k.read('half1', i)
    dy = k.read('half1', k.op('add', i, QN))
    car = [k.fs(f(0), dx), k.fs(f(0), dy), dx, dy]
    rif = q_flow(k, x, y)
    base = [k.lerp(r, c, t) for r, c in zip(rif, car)]
    for c, val in enumerate(base):
        _bq_st(k, s, k.op('add', i, c * QN), val)
    b_rd = [_half_round(k, val) for val in base]
    k.store('half0', i, k.fm(k.fs(b_rd[2], b_rd[0]), f(.5)))
    k.store('half0', k.op('add', i, QN), k.fm(k.fs(b_rd[3], b_rd[1]), f(.5)))


def tr_pair_cost(k, s):
    """Quarter-grid photometric cost: candidate 0 = (-half1, +half1), candidate 1 = base_q (zero_cost4)."""
    i, x, y = k.init(QW, QH, 1, 'reset_flag')
    dx = k.read('half1', i)
    dy = k.read('half1', k.op('add', i, QN))
    base = [_bq_ld(k, s, k.op('add', i, c * QN)) for c in range(4)]
    pairs = [[k.fs(f(0), dx), k.fs(f(0), dy), dx, dy], base]
    for c, (ax, ay, bx, by) in enumerate(pairs):
        a = q_sample(k, 'a4', x, y, ax, ay, 7)
        b = q_sample(k, 'b4', x, y, bx, by, 7)
        diff = [k.fn('fabs', k.fs(k.channel(a, j), k.channel(b, j))) for j in range(3)]
        k.store('lk_costs', k.op('add', i, c * QN), k.fm(k.fa(k.fa(diff[0], diff[1]), diff[2]), f(1 / 3)))


def tr_mix_mask(k, s):
    """Blend base_q and (-half1, +half1) by box3(lk_confidence) -> corrected_flow, plus OOB-guarded mask -> zero_weight."""
    i, x, y = k.init(QW, QH, 1, 'reset_flag')
    tier, _ = _oflags(k, s)
    t = _trust_box3(k, x, y)
    dx = k.read('half1', i)
    dy = k.read('half1', k.op('add', i, QN))
    sym = [k.fs(f(0), dx), k.fs(f(0), dy), dx, dy]
    base = [_bq_ld(k, s, k.op('add', i, c * QN)) for c in range(4)]
    q = [k.lerp(b, sv, t) for b, sv in zip(base, sym)]
    k.store_vector('corrected_flow', i, q)

    xf, yf = k.cf(x), k.cf(y)
    ax, ay = k.fa(xf, q[0]), k.fa(yf, q[1])
    bx, by = k.fa(xf, q[2]), k.fa(yf, q[3])
    in_a = k.op('and',
                k.op('and', k.compare('oge', ax, f(0), 'float'), k.compare('ole', ax, f(QW - 1), 'float'), 'i1'),
                k.op('and', k.compare('oge', ay, f(0), 'float'), k.compare('ole', ay, f(QH - 1), 'float'), 'i1'), 'i1')
    in_b = k.op('and',
                k.op('and', k.compare('oge', bx, f(0), 'float'), k.compare('ole', bx, f(QW - 1), 'float'), 'i1'),
                k.op('and', k.compare('oge', by, f(0), 'float'), k.compare('ole', by, f(QH - 1), 'float'), 'i1'), 'i1')
    is_lite = k.compare('eq', tier, 1)
    mq = k.channel(q_sample(k, 'mask', x, y, mask=1), 0)
    m_damped = k.fa(f(.5), k.fm(f(.5), k.fs(mq, f(.5))))
    m_base = k.sel(is_lite, m_damped, f(.5))
    only_a = k.op('and', in_a, k.op('xor', in_b, 'true', 'i1'), 'i1')
    only_b = k.op('and', in_b, k.op('xor', in_a, 'true', 'i1'), 'i1')
    m = k.sel(only_a, f(1), k.sel(only_b, f(0), m_base))
    if s.get('subflags') is not None:
        from emit import subfix_quarter_eval
        word = k.v(f'extractelement <4 x i32> {k.desc(s["subflags"])},i32 0')
        subfix = k.compare('ne', k.op('and', word, 256), 0)
        k.e(f'  br i1 {subfix},label %tr_sf,label %tr_sf_done')
        k.e('tr_sf:')
        da_q, db_q, nt_q = subfix_quarter_eval(k, s, x, y, q, m, k.fs(f(1), m), flow_mode='half1', hist_ch2=False)
        sd_q = k.fs(da_q, db_q)
        pos_h = k.index(0, x, y, 512, 270)
        k.store('protect4', k.op('add', k.op('shl', pos_h, 2), 2), sd_q)
        k.store('protect4', k.op('add', k.op('shl', pos_h, 2), 3), nt_q)
        k.e('  br label %tr_sf_done')
        k.e('tr_sf_done:')
    k.store('zero_weight', i, m)


def tr_gather_fast(k, s):
    """Fast 1080p (and 720p V720) gather: 8x8 2D wave tiles, bilinear field+mask, %owners stationary gate, hud.x guard."""
    k.gx, k.gy = (FULL_W // 8) * (FULL_H // 8), 1
    tx = k.op('urem', '%gx', FULL_W // 8)
    ty = k.op('udiv', '%gx', FULL_W // 8)
    x = k.op('add', k.op('shl', tx, 3), k.op('and', '%tid', 7))
    y = k.op('add', k.op('shl', ty, 3), k.op('lshr', '%tid', 3))
    reset = k.read('reset_flag', 0)
    paused = k.compare('une', reset, f(0), 'float')
    k.e(f'  br i1 {paused},label %copy,label %infer')
    k.e('copy:')
    k.tstore('mid', x, y, k.tex('b', x, y))
    k.e('  br label %exit')
    k.e('infer:')
    u = k.fm(k.fa(k.cf(x), f(.5)), f(1 / FULL_W))
    v = k.fm(k.fa(k.cf(y), f(.5)), f(1 / FULL_H))
    field = k.tex('corrected', u, v, True)
    # tr_mix_mask wrote the OOB-guarded 480x270 R32F blend mask into zero_weight (already bound at T# 'zero', t + 112)
    mask = k.channel(k.tex('zero', u, v, True, 1), 0)
    has_sf = s.get('steady', True) and (s.get('subflags') is not None)
    subfix = None
    if has_sf:
        from emit import subfix_lean_hf_drop, subfix_lean_dest_core, _sf_mad3, _sf_max
        word = k.v(f'extractelement <4 x i32> {k.desc(s["subflags"])},i32 0')
        subfix = k.compare('ne', k.op('and', word, 256), 0)
    protect = k.channel(k.tex('hud', u, v, True, 1), 0)
    d = [k.channel(field, c) for c in range(4)]
    au = k.fa(u, k.fm(d[0], f(1 / QW)))
    av = k.fa(v, k.fm(d[1], f(1 / QH)))
    bu = k.fa(u, k.fm(d[2], f(1 / QW)))
    bv = k.fa(v, k.fm(d[3], f(1 / QH)))

    if s.get('steady', True):
        def ramp(dx, dy):
            ax_, ay_ = k.fn('fabs', dx), k.fn('fabs', dy)
            ext = k.v(f'call float @llvm.maxnum.f32(float {ax_},float {ay_})')
            return k.clampf(k.fm(k.fs(ext, f(.80)), f(1 / .65)), 0, 1)
        sa, sb = ramp(d[0], d[1]), ramp(d[2], d[3])
        motion = k.v(f'call float @llvm.maxnum.f32(float {sa},float {sb})')
        inv_mask = k.fs(f(1), mask)
        moving = k.compare('ogt', motion, f(0), 'float')
        k.e(f'  br i1 {moving},label %owners,label %sample')
        k.e('owners:')

        def keep(su, sv, shift):
            src = k.channel(k.tex('hud', su, sv, True, 3), 1)
            trust = k.clampf(k.fm(k.fs(src, f(.60)), f(1 / .40)), 0, 1)
            return k.fs(f(1), k.fm(trust, shift))

        wa = k.fm(mask, keep(au, av, sa))
        wb = k.fm(inv_mask, keep(bu, bv, sb))
        tot = k.fa(wa, wb)
        safe = k.v(f'call float @llvm.maxnum.f32(float {tot},float {f(.0001)})')
        inv = k.fn('amdgcn.rcp', safe)
        na, nb = k.fm(wa, inv), k.fm(wb, inv)
        recheck = k.clampf(k.fm(k.fs(f(.18), tot), f(1 / .18)), 0, 1)
        k.e('  br label %sample')
        k.e('sample:')
        w_a = k.v(f'phi float [{mask},%infer],[{na},%owners]')
        w_b = k.v(f'phi float [{inv_mask},%infer],[{nb},%owners]')
        fallback = k.v(f'phi float [{f(0)},%infer],[{recheck},%owners]')
    a = k.tex('a', au, av, True, 7)
    b = k.tex('b', bu, bv, True, 7)
    if s.get('steady', True):
        if has_sf:
            ac = [k.channel(a, c) for c in range(3)]
            bc = [k.channel(b, c) for c in range(3)]
            dab = _sf_mad3(k, ac, bc)
            run_sf = k.op('and', subfix, k.op('and', moving, k.compare('ogt', dab, f(.025), 'float'), 'i1'), 'i1')
            k.e(f'  br i1 {run_sf},label %sf_conf,label %sf_conf_done')
            k.e('sf_conf:')
            da_f, db_f = subfix_lean_hf_drop(k, au, av, bu, bv, ac, bc, dab, sa, sb, w_a, w_b)
            sd_q = k.channel(k.tex('hud', k.op('lshr', x, 2), k.op('lshr', y, 2), mask=15), 2)
            da_q = _sf_max(k, sd_q, f(0))
            db_q = _sf_max(k, k.fs(f(0), sd_q), f(0))
            da_m = _sf_max(k, da_q, da_f)
            db_m = _sf_max(k, db_q, db_f)
            da_s = k.fm(da_m, k.fs(f(1), db_m))
            db_s = k.fm(db_m, k.fs(f(1), da_m))
            wa_s = k.fm(w_a, k.fs(f(1), da_s))
            wb_s = k.fm(w_b, k.fs(f(1), db_s))
            tot_s = k.fa(wa_s, wb_s)
            inv_s = k.fn('amdgcn.rcp', _sf_max(k, tot_s, f(.0001)))
            na_s, nb_s = k.fm(wa_s, inv_s), k.fm(wb_s, inv_s)
            fb_s = _sf_max(k, fallback, k.clampf(k.fm(k.fs(f(.18), tot_s), f(1 / .18)), 0, 1))
            k.e('  br label %sf_conf_done')
            k.e('sf_conf_done:')
            w_a = k.v(f'phi float [{w_a},%sample],[{na_s},%sf_hfb_done]')
            w_b = k.v(f'phi float [{w_b},%sample],[{nb_s},%sf_hfb_done]')
            fallback = k.v(f'phi float [{fallback},%sample],[{fb_s},%sf_hfb_done]')
            sample_lbl = 'sf_conf_done'
        else:
            sample_lbl = 'sample'
        rgb = [k.fa(k.fm(k.channel(a, c), w_a), k.fm(k.channel(b, c), w_b)) for c in range(3)]
        protect = k.v(f'call float @llvm.maxnum.f32(float {protect},float {fallback})')
    else:
        rgb = [k.lerp(k.channel(b, c), k.channel(a, c), mask) for c in range(3)]
        sample_lbl = 'infer'
    ui = k.compare('ogt', protect, f(0), 'float')
    k.e(f'  br i1 {ui},label %hud_blend,label %render')
    k.e('hud_blend:')
    a0 = k.tex('a', x, y, mask=7)
    b0 = k.tex('b', x, y, mask=7)
    still = [k.fm(k.fa(k.channel(a0, c), k.channel(b0, c)), f(.5)) for c in range(3)]
    fb = [k.sel(subfix, k.channel(b0, c), still[c]) for c in range(3)] if subfix is not None else still
    new = [k.lerp(rgb[c], fb[c], protect) for c in range(3)]
    k.e('  br label %render')
    k.e('render:')
    out = [k.v(f'phi float [{rgb[c]},%{sample_lbl}],[{new[c]},%hud_blend]') for c in range(3)]
    if subfix is not None:
        k.e(f'  br i1 {subfix},label %sf_dest_chk,label %sf_dest_done')
        k.e('sf_dest_chk:')
        nt_d = k.channel(k.tex('hud', k.op('lshr', x, 2), k.op('lshr', y, 2), mask=15), 3)
        k.e(f'  br i1 {k.compare("ogt", nt_d, f(0), "float")},label %sf_dest_pre,label %sf_dest_done')
        k.e('sf_dest_pre:')
        o_sf, o_lbl = subfix_lean_dest_core(k, x, y, out, nt_d, 'sf_dest_pre')
        k.e('  br label %sf_dest_done')
        k.e('sf_dest_done:')
        out = [k.v(f'phi float [{out[c]},%render],[{out[c]},%sf_dest_chk],[{o_sf[c]},%{o_lbl}]') for c in range(3)]
    k.tstore('mid', x, y, k.vec(out + [f(1)]))


def lite_order(steps):
    """CV_GOV_LITE own-flow dispatch order (<= 3.0 ms target on base PS4)."""
    names = [s['name'] for s in steps]
    rife_end = names.index('field1')
    order = list(range(rife_end + 1)) + [names.index('texture_fields')]
    order += [names.index(n) for n in (
        'tr_pyr_feat', 'tr_seed60',
        'tr_lk_pyr', 'tr_box_pyr', 'tr_up_pyr', 'tr_adv_lvl',
        'tr_lk_pyr', 'tr_box_pyr', 'tr_up_pyr', 'tr_adv_lvl',
        'tr_lk_pyr', 'tr_copy_pyr', 'tr_lk_pyr', 'tr_box_pyr', 'tr_up240_q',
        'lk_cost', 'lk_cost_h', 'lk_confidence',
        'lk_features', 'tr_lite_base', 'lk_step1',
        'tr_pair_cost', 'lk_cost_h', 'lk_confidence', 'tr_mix_mask',
    )]
    if 'depth_near' in names:
        order.append(names.index('depth_near'))
    order += [names.index('tr_gather_fast'), names.index('retain_b')]
    return order


def cheap_order(steps):
    """CV_GOV_CHEAP own-flow dispatch order (<= 1.8 ms target on base PS4, zero RIFE, zero 480p LK)."""
    names = [s['name'] for s in steps]
    hud_idx = names.index('hud_anchor') if 'hud_anchor' in names else names.index('hud')
    order = list(range(hud_idx + 1))
    order += [names.index(n) for n in (
        'tr_pyr_feat', 'tr_seed30',
        'tr_lk_pyr', 'tr_copy_pyr', 'tr_lk_pyr', 'tr_box_pyr', 'tr_up_pyr', 'tr_adv_lvl',
        'tr_lk_pyr', 'tr_copy_pyr', 'tr_lk_pyr', 'tr_box_pyr', 'tr_up_pyr', 'tr_adv_lvl',
        'tr_lk_pyr', 'tr_copy_pyr', 'tr_lk_pyr', 'tr_box_pyr', 'tr_up_pyr', 'tr_adv_lvl',
        'tr_lk_pyr', 'tr_copy_pyr', 'tr_lk_pyr', 'tr_box_pyr', 'tr_up240_q',
        'tr_pair_cost', 'lk_cost_h', 'lk_confidence', 'tr_mix_mask',
    )]
    if 'depth_near' in names:
        order.append(names.index('depth_near'))
    order += [names.index('tr_gather_fast'), names.index('retain_b')]
    return order


def check_tiers_layout(buffers, steps, work, gmv=None, pcb=None):
    """Verify per-step and live-interval byte disjointness across lite_order, cheap_order, and shadow gmv tail."""
    reg = {k: (b.offset, b.size) for k, b in buffers.items() if k not in ('weights', 'depth_a', 'depth_b')}
    persistent = {'encode_0_3_float', 'previous_static4', 'still_history4', 'zero_evidence4', 'reset_flag'} & set(reg)
    for name, off, sz, keep in TR_VBUF_SPEC:
        assert off + sz <= work, (name, off, sz, work)
        tag = f'tr:{name}'
        reg[tag] = (off, sz)
        if keep:
            persistent.add(tag)
    extra_uses = dict(TR_USES)
    if 'tr:base_q' in reg:
        for n in TR_LOWBIT_USES:
            extra_uses[n] += ('tr:base_q',)
    if gmv:
        for g, (o, b) in gmv.items():
            reg[g] = (o, b)
        extra_uses.update({
            'gmv_clear': ('gmv_key',),
            'gmv_splat': ('gmv_key', 'gmv_vec') + (('zidx',) if pcb and 'zidx' in pcb else ()),
            'gmv_resolve': ('gmv_key', 'gmv_vec', 'gmv_mask', 'gmv_stats', 'corrected_flow', 'edge_guide4', 'a4', 'b4', 'reset_flag'),
        })
    if pcb and 'zidx' in pcb:
        reg['zidx'] = pcb['zidx']
        extra_uses['depth_near'] = ('zidx',)

    names = [s['name'] for s in steps]
    sh_tail = [names.index(n) for n in ('gmv_clear', 'gmv_splat', 'gmv_resolve')] if gmv else []
    for label, base_ord in (('lite', lite_order(steps)), ('cheap', cheap_order(steps))):
        orders = [(label, base_ord)]
        if sh_tail:
            orders.append((label + '_shadow', base_ord[:-1] + sh_tail + [base_ord[-1]]))
        for olabel, order in orders:
            after_gmv = False
            for si in order:
                s = steps[si]
                if s['kind'] == 'warp_prepare':
                    continue
                touched = [t for t in dict.fromkeys([*s['inputs'], *s['outputs'], *extra_uses.get(s['name'], ())]) if t in reg]
                by_off = sorted(touched, key=lambda t: reg[t][0])
                for a, b in zip(by_off, by_off[1:]):
                    oa, sa = reg[a]
                    ob, _ = reg[b]
                    assert oa + sa <= ob, (olabel, 'step overlap', s['name'], a, (oa, oa + sa), b, ob)
                if after_gmv:
                    og, sg = reg['gmv_stats']
                    for t in touched:
                        ot, st = reg[t]
                        assert og + sg <= ot or ot + st <= og, (olabel, 'post-gmv_resolve clobbers gmv_stats', s['name'], t)
                if s['name'] == 'gmv_resolve':
                    after_gmv = True
            touched_all = set()
            spans = {}
            for pos, si in enumerate(order):
                s = steps[si]
                if s['kind'] == 'warp_prepare':
                    continue
                for t in dict.fromkeys([*s['inputs'], *s['outputs'], *extra_uses.get(s['name'], ())]):
                    if t in reg:
                        touched_all.add(t)
                        lo, hi = spans.get(t, (pos, pos))
                        spans[t] = (min(lo, pos), max(hi, pos))
            # live-interval disjointness of the private tr: V#s (as C2.check_c2_layout): a tr: buffer and any other
            # one live at the same time along this order (first to last touch) must not share bytes
            for p in persistent:
                if p in spans:
                    spans[p] = (0, len(order))
            by_off = sorted(spans, key=lambda t: reg[t][0])
            for i, a in enumerate(by_off):
                oa, sa = reg[a]
                la, ha = spans[a]
                for b in by_off[i + 1:]:
                    ob, sb = reg[b]
                    if ob >= oa + sa:
                        break
                    if sa and sb and (a.startswith('tr:') or b.startswith('tr:')):
                        lb, hb = spans[b]
                        assert hb < la or ha < lb, (olabel, 'live overlap', a, (oa, oa + sa), spans[a], b, (ob, ob + sb), spans[b])
            for p in persistent:
                op, sp = reg[p]
                for t in touched_all:
                    if t == p:
                        continue
                    ot, st = reg[t]
                    assert op + sp <= ot or ot + st <= op, (olabel, 'persistent overlap', p, (op, op + sp), t, (ot, ot + st))


EMITTERS = {
    'tr_pyr_feat':    tr_pyr_feat,
    'tr_seed30':      tr_seed30,
    'tr_seed60':      tr_seed60,
    'tr_lk_pyr':      tr_lk_pyr,
    'tr_copy_pyr':    tr_copy_pyr,
    'tr_box_pyr':     tr_box_pyr,
    'tr_up_pyr':      tr_up_pyr,
    'tr_adv_lvl':     tr_adv_lvl,
    'tr_up240_q':     tr_up240_q,
    'tr_lite_base':   tr_lite_base,
    'tr_pair_cost':   tr_pair_cost,
    'tr_mix_mask':    tr_mix_mask,
    'tr_gather_fast': tr_gather_fast,
}
