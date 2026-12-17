"""Game depth in the canvas (depth_fg titles only; tools/depth_eval/zmbs.py is the torch model of these passes).

depth_near: one lane per quarter cell reads four samples of the game's depth target (T# at step['ztex'], filled by
            the runtime from gv_zfg_target) and stores the nearest (reverse Z: max; normal Z: 1 - min) as FP16 into
            'depth_b'. The runtime swaps the 'depth_a' / 'depth_b' descriptors every frame, so 'depth_a' holds the
            previous frame's (= A's) depth.
depth_mbs:  same-layer block search on the quarter grid, only in tiles with a depth edge within 8 cells. Integer half
            shift h (A at x-h, B at x+h), |h| <= 8, coarse step then +-2 / +-1, window SAD of gray over pixels whose
            near depth is within 20 % of the window centre in both frames, decided per 2x2 block. Taken only when the
            layers at both ends agree, the window was not left (|h| < 8) and the cost beats our flow's same-layer cost
            (K * ours - M) or, nearest wins, the MBS layer is clearly nearer than where our flow lands and still matches
            (<= NW0 * ours + NW1). Then one symmetric LK step per cell (3x3, layer weights, Cauchy). Writes
            corrected_flow and the zero candidate's cost channel 1 of the accepted cells only.
Both passes exit at once when the runtime flags say depth is off: the generated frame is then the old one exactly.
Flags (16 bytes at step['zflags']): x = depth read this frame, y = depth A and B valid (MBS may run), z = reverse Z.
"""
from emit import f, QW, QH, QN, q_sample

HMAX = 8


def _flags(k, s):
    d = k.desc(s['zflags'])
    return [k.v(f'extractelement <4 x i32> {d},i32 {i}') for i in range(3)]


def depth_near(k, s):
    i, x, y = k.init(QW, QH, 1)
    read, _, rev = _flags(k, s)
    on = k.compare('ne', read, 0)
    k.e(f'  br i1 {on},label %zread,label %exit')
    k.e('zread:')
    t = k.desc(s['ztex'], 8)
    vals = []
    for ox, oy in ((1, 1), (3, 1), (1, 3), (3, 3)):
        px = k.op('add', k.op('shl', x, 2), ox)
        py = k.op('add', k.op('shl', y, 2), oy)
        c = k.v(f'call <4 x float> @llvm.amdgcn.image.load.2d.v4f32.i32(i32 1,i32 {px},i32 {py},<8 x i32> {t},i32 0,i32 0)')
        vals.append(k.channel(c, 0))
    mx, mn = vals[0], vals[0]
    for v in vals[1:]:
        mx = k.v(f'call float @llvm.maxnum.f32(float {mx},float {v})')
        mn = k.v(f'call float @llvm.minnum.f32(float {mn},float {v})')
    near = k.sel(k.compare('ne', rev, 0), mx, k.fs(f(1), mn))
    near = k.clampf(near, 0, 1)     # NaN / garbage -> [0, 1]
    k.store('depth_b', i, near)
    if s.get('zidx'):
        # speed3: the F1q index of these 4 texels for gmv_splat(_w) / pc_vcopy (zidx, f1q_sample 'load'), only in mv
        # frames (gtable flags.x: the zidx V# is set in that frame); zidx lies in bytes no buffer of any order uses
        # before pc_vcopy (the work tail after the graph buffers; pc-lite: placed last)
        gon = k.compare('ne', k.v(f'extractelement <4 x i32> {k.desc(s["gtable"])},i32 0'), 0)
        k.e(f'  br i1 {gon},label %zpack,label %exit')
        k.e('zpack:')
        _f1q_store(k, s, i, _f1q_pick(k, k.compare('ne', rev, 0), vals))


def depth_mbs(k, s):
    K, M = s.get('K', .45), s.get('M', .004)
    NW = s.get('NW')
    r = s.get('win', 1)
    step = s.get('step', 4)
    B = 2                                       # 2x2 cells per lane, 16x16 cells per group
    T = 8 * B
    HALO = HMAX + r + 1                         # search + window + gradient
    RW = T + 2 * HALO
    RN = RW * RW
    GA, ZA, GB, ZB, FLAG = 0, RN, 2 * RN, 3 * RN, 4 * RN
    k.lds = True
    k.lds_floats = 4 * RN + 4
    k.gx, k.gy = (QW + T - 1) // T, (QH + T - 1) // T
    _, use, _ = _flags(k, s)
    reset = k.read('reset_flag', 0)
    good = k.op('and', k.compare('ne', use, 0), k.compare('oeq', reset, f(0), 'float'), 'i1')
    k.e(f'  br i1 {good},label %work,label %exit')
    k.e('work:')
    X0 = k.op('mul', '%gx', T)
    Y0 = k.op('mul', '%gy', T)

    def lds_at(base, lx, ly):
        return k.lds_load(k.op('add', k.op('add', k.op('mul', ly, RW), lx), base))

    def half(v):
        return k.cast('fpext', k.cast('fptrunc', v, 'float', 'half'), 'half', 'float')

    def gray_tex(name, x, y):
        c = k.tex(name, x, y, mask=7)
        return half(k.gray([k.channel(c, j) for j in range(3)]))

    # 1. region: gray and near depth of A and B, replicate outside the frame
    zero_lane = k.compare('eq', '%tid', 0)
    k.e(f'  br i1 {zero_lane},label %flag0,label %after_flag0')
    k.e('flag0:')
    k.lds_store(FLAG, f(0))
    k.e('  br label %after_flag0')
    k.e('after_flag0:')
    chunks = (RN + 63) // 64
    def load_body(c, a):
        idx = k.op('add', '%tid', k.op('shl', c, 6))
        ok = k.compare('ult', idx, RN)
        k.blocks = getattr(k, 'blocks', 0) + 1
        k.e(f'  br i1 {ok},label %mbs_ld,label %mbs_ld_done')
        k.e('mbs_ld:')
        cx = k.clip(k.op('add', k.op('sub', X0, HALO), k.op('urem', idx, RW)), 0, QW - 1)
        cy = k.clip(k.op('add', k.op('sub', Y0, HALO), k.op('udiv', idx, RW)), 0, QH - 1)
        p = k.op('add', k.op('mul', cy, QW), cx)
        k.lds_store(k.op('add', idx, GA), gray_tex('a4', cx, cy))
        k.lds_store(k.op('add', idx, ZA), k.read('depth_a', p))
        k.lds_store(k.op('add', idx, GB), gray_tex('b4', cx, cy))
        k.lds_store(k.op('add', idx, ZB), k.read('depth_b', p))
        k.e('  br label %mbs_ld_done')
        k.e('mbs_ld_done:')
        return a
    k.accumulate('mbs_load', chunks, [], load_body)
    k.barrier()

    # 2. tile active: a depth edge (4-neighbour |dz| > .5 max) within 8 cells of the tile
    def jump(a, b):
        d = k.fn('fabs', k.fs(a, b))
        m = k.v(f'call float @llvm.maxnum.f32(float {a},float {b})')
        return k.compare('ogt', d, k.fm(m, f(.5)), 'float')
    E = T + 16
    def edge_body(c, a):
        idx = k.op('add', '%tid', k.op('shl', c, 6))
        lx = k.op('add', k.op('urem', idx, E), HALO - 8)
        ly = k.op('add', k.op('udiv', idx, E), HALO - 8)
        edge = None
        for base in (ZA, ZB):
            z0 = lds_at(base, lx, ly)
            zr = lds_at(base, k.op('add', lx, 1), ly)
            zd = lds_at(base, lx, k.op('add', ly, 1))
            e = k.op('or', jump(z0, zr), jump(z0, zd), 'i1')
            edge = e if edge is None else k.op('or', edge, e, 'i1')
        k.blocks = getattr(k, 'blocks', 0) + 1
        k.e(f'  br i1 {edge},label %mbs_ed,label %mbs_ed_done')
        k.e('mbs_ed:')
        k.lds_store(FLAG, f(1))
        k.e('  br label %mbs_ed_done')
        k.e('mbs_ed_done:')
        return a
    k.accumulate('mbs_edge', E * E // 64, [], edge_body)
    k.barrier()
    active = k.compare('one', k.lds_load(FLAG), f(0), 'float')
    k.e(f'  br i1 {active},label %search,label %exit')
    k.e('search:')

    # 3. one 2x2 block per lane: representative cell (top-left + (1, 1), clamped into the frame)
    bx = k.op('and', '%tid', 7)
    by = k.op('lshr', '%tid', 3)
    cx0 = k.op('add', X0, k.op('shl', bx, 1))
    cy0 = k.op('add', Y0, k.op('shl', by, 1))
    inside = k.op('and', k.compare('ult', cx0, QW), k.compare('ult', cy0, QH), 'i1')
    k.e(f'  br i1 {inside},label %block,label %exit')
    k.e('block:')
    rx = k.clip(k.op('add', cx0, 1), 0, QW - 1)
    ry = k.clip(k.op('add', cy0, 1), 0, QH - 1)
    rlx = k.op('add', k.op('sub', rx, X0), HALO)
    rly = k.op('add', k.op('sub', ry, Y0), HALO)

    def same(zn, zc):
        lim = k.fa(k.fm(zc, f(.2)), f(1e-6))
        return k.compare('ole', k.fn('fabs', k.fs(zn, zc)), lim, 'float')

    def cost(hx, hy):
        """same-layer window SAD at integer half shift (i32 hx, hy); 9 = invalid"""
        alx, aly = k.op('sub', rlx, hx), k.op('sub', rly, hy)
        blx, bly = k.op('add', rlx, hx), k.op('add', rly, hy)
        zac, zbc = lds_at(ZA, alx, aly), lds_at(ZB, blx, bly)
        sad, n = f(0), f(0)
        for dy in range(-r, r + 1):
            for dx in range(-r, r + 1):
                ax_, ay_ = k.op('add', alx, dx), k.op('add', aly, dy)
                bx_, by_ = k.op('add', blx, dx), k.op('add', bly, dy)
                w = k.op('and', same(lds_at(ZA, ax_, ay_), zac), same(lds_at(ZB, bx_, by_), zbc), 'i1')
                d = k.fn('fabs', k.fs(lds_at(GA, ax_, ay_), lds_at(GB, bx_, by_)))
                sad = k.fa(sad, k.sel(w, d, f(0)))
                n = k.fa(n, k.sel(w, f(1), f(0)))
        mz = k.v(f'call float @llvm.maxnum.f32(float {zac},float {zbc})')
        agree = k.compare('ole', k.fn('fabs', k.fs(zac, zbc)), k.fa(k.fm(mz, f(.25)), f(1e-6)), 'float')
        ok = k.op('and', k.compare('oge', n, f(3), 'float'), agree, 'i1')
        nn = k.v(f'call float @llvm.maxnum.f32(float {n},float {f(1)})')
        c = k.sel(ok, k.fm(sad, k.fn('amdgcn.rcp', nn)), f(9))
        h2 = k.cf(k.op('add', k.op('mul', hx, hx), k.op('mul', hy, hy)))
        return k.fa(c, k.fm(h2, f(8e-5)))

    def visit(tag, count, hxy):
        def body(j, a):
            hx, hy = hxy(j, a)
            c = cost(hx, hy)
            better = k.compare('olt', c, a[0], 'float')
            return [k.sel(better, c, a[0]), k.sel(better, k.cf(hx), a[1]), k.sel(better, k.cf(hy), a[2])]
        return body

    n1 = 2 * HMAX // step + 1
    def coarse(j, a):
        hx = k.op('sub', k.op('mul', k.op('urem', j, n1), step), HMAX)
        hy = k.op('sub', k.op('mul', k.op('udiv', j, n1), step), HMAX)
        return hx, hy
    best = k.accumulate('coarse', n1 * n1, [f(9), f(0), f(0)], visit('coarse', n1 * n1, coarse))
    for sstep in ([2, 1] if step == 4 else [1]):
        cx_ = k.cast('fptosi', best[1], 'float', 'i32')
        cy_ = k.cast('fptosi', best[2], 'float', 'i32')
        def ring(j, a, cx_=cx_, cy_=cy_, sstep=sstep):
            ox = k.op('mul', k.op('sub', k.op('urem', j, 3), 1), sstep)
            oy = k.op('mul', k.op('sub', k.op('udiv', j, 3), 1), sstep)
            return k.clip(k.op('add', cx_, ox), -HMAX, HMAX), k.clip(k.op('add', cy_, oy), -HMAX, HMAX)
        best = k.accumulate(f'refine{sstep}', 9, best, visit(f'refine{sstep}', 9, ring))
    bc, bhx, bhy = best
    hx = k.cast('fptosi', bhx, 'float', 'i32')
    hy = k.cast('fptosi', bhy, 'float', 'i32')

    # 4. guard: our flow's same-layer cost at the representative cell (gray bilinear, depth nearest)
    fl = k.tex('corrected', rx, ry)
    fa = [k.channel(fl, 0), k.channel(fl, 1)]
    fb = [k.channel(fl, 2), k.channel(fl, 3)]

    def zat(name, x, y, ox, oy):
        px = k.cast('fptosi', k.fn('floor', k.fa(k.fa(k.cf(x), ox), f(.5))), 'float', 'i32')
        py = k.cast('fptosi', k.fn('floor', k.fa(k.fa(k.cf(y), oy), f(.5))), 'float', 'i32')
        return k.read(name, k.op('add', k.op('mul', k.clip(py, 0, QH - 1), QW), k.clip(px, 0, QW - 1)))

    def gat(name, x, y, ox, oy):
        c = q_sample(k, name, x, y, ox, oy, 7)
        return half(k.gray([k.channel(c, j) for j in range(3)]))
    da, db = zat('depth_a', rx, ry, *fa), zat('depth_b', rx, ry, *fb)
    sad, n = f(0), f(0)
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            xx, yy = k.op('add', rx, dx), k.op('add', ry, dy)
            w = k.op('and', same(zat('depth_a', xx, yy, *fa), da), same(zat('depth_b', xx, yy, *fb), db), 'i1')
            d = k.fn('fabs', k.fs(gat('a4', xx, yy, *fa), gat('b4', xx, yy, *fb)))
            sad = k.fa(sad, k.sel(w, d, f(0)))
            n = k.fa(n, k.sel(w, f(1), f(0)))
    nn = k.v(f'call float @llvm.maxnum.f32(float {n},float {f(1)})')
    ours = k.sel(k.compare('oge', n, f(3), 'float'), k.fm(sad, k.fn('amdgcn.rcp', nn)), f(9))
    rule = k.compare('ole', bc, k.fs(k.fm(ours, f(K)), f(M)), 'float')
    if NW:
        zm = k.v(f'call float @llvm.minnum.f32(float {lds_at(ZA, k.op("sub", rlx, hx), k.op("sub", rly, hy))},'
                 f'float {lds_at(ZB, k.op("add", rlx, hx), k.op("add", rly, hy))})')
        zo = k.v(f'call float @llvm.minnum.f32(float {da},float {db})')
        nearer = k.compare('ogt', zm, k.fa(k.fm(zo, f(1.25)), f(1e-6)), 'float')
        match = k.compare('ole', bc, k.fa(k.fm(ours, f(NW[0])), f(NW[1])), 'float')
        rule = k.op('or', rule, k.op('and', nearer, match, 'i1'), 'i1')
    hxa = k.v(f'call i32 @llvm.smax.i32(i32 {hx},i32 {k.op("sub", 0, hx)})')
    hya = k.v(f'call i32 @llvm.smax.i32(i32 {hy},i32 {k.op("sub", 0, hy)})')
    inner = k.op('and', k.compare('slt', hxa, HMAX), k.compare('slt', hya, HMAX), 'i1')
    take = k.op('and', k.op('and', k.compare('olt', bc, f(8), 'float'), inner, 'i1'), rule, 'i1')
    k.e(f'  br i1 {take},label %accept,label %exit')
    k.e('accept:')

    # 5. one symmetric LK step per cell of the block (3x3, layer weights, Cauchy), then store
    for cell in range(B * B):
        cx = k.op('add', cx0, cell % B)
        cy = k.op('add', cy0, cell // B)
        tag = f'cell{cell}'
        ins = k.op('and', k.compare('ult', cx, QW), k.compare('ult', cy, QH), 'i1')
        k.e(f'  br i1 {ins},label %{tag},label %after_{tag}')
        k.e(f'{tag}:')
        lx = k.op('add', k.op('sub', cx, X0), HALO)
        ly = k.op('add', k.op('sub', cy, Y0), HALO)
        alx, aly = k.op('sub', lx, hx), k.op('sub', ly, hy)
        blx, bly = k.op('add', lx, hx), k.op('add', ly, hy)
        zac, zbc = lds_at(ZA, alx, aly), lds_at(ZB, blx, bly)
        S = [f(0)] * 6
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                ax_, ay_ = k.op('add', alx, dx), k.op('add', aly, dy)
                bx_, by_ = k.op('add', blx, dx), k.op('add', bly, dy)
                w = k.op('and', same(lds_at(ZA, ax_, ay_), zac), same(lds_at(ZB, bx_, by_), zbc), 'i1')
                def g(base, x, y):
                    gx = k.fm(k.fs(lds_at(base, k.op('add', x, 1), y), lds_at(base, k.op('sub', x, 1), y)), f(.5))
                    gy = k.fm(k.fs(lds_at(base, x, k.op('add', y, 1)), lds_at(base, x, k.op('sub', y, 1))), f(.5))
                    return gx, gy
                agx, agy = g(GA, ax_, ay_)
                bgx, bgy = g(GB, bx_, by_)
                ix, iy = k.fa(agx, bgx), k.fa(agy, bgy)
                e = k.fs(lds_at(GB, bx_, by_), lds_at(GA, ax_, ay_))
                q = k.fm(e, f(1 / .03))
                c = k.fn('amdgcn.rcp', k.fa(f(1), k.fm(q, q)))
                c = k.v(f'call float @llvm.maxnum.f32(float {c},float {f(.2)})')
                c = k.sel(w, c, f(0))
                terms = [k.fm(ix, ix), k.fm(ix, iy), k.fm(iy, iy), k.fm(ix, e), k.fm(iy, e)]
                S = [k.fa(S[j], k.fm(c, terms[j])) for j in range(5)] + [k.fa(S[5], c)]
        nrm = k.v(f'call float @llvm.maxnum.f32(float {S[5]},float {f(1e-6)})')
        inv = k.fn('amdgcn.rcp', nrm)
        xx, xy, yy, ex, ey = [k.fm(v, inv) for v in S[:5]]
        xx, yy = k.fa(xx, f(.00008)), k.fa(yy, f(.00008))
        det = k.v(f'call float @llvm.maxnum.f32(float {k.fs(k.fm(xx, yy), k.fm(xy, xy))},float {f(1e-8)})')
        rdet = k.fn('amdgcn.rcp', det)
        ddx = k.clampf(k.fm(k.fs(k.fm(yy, ex), k.fm(xy, ey)), rdet), -.65, .65)
        ddy = k.clampf(k.fm(k.fs(k.fm(xx, ey), k.fm(xy, ex)), rdet), -.65, .65)
        nx, ny = k.fs(bhx, ddx), k.fs(bhy, ddy)
        mx, my = k.fs(f(0), nx), k.fs(f(0), ny)
        pos = k.op('add', k.op('mul', cy, QW), cx)
        k.store_vector('corrected_flow', pos, [mx, my, nx, ny])
        wa = q_sample(k, 'a4', cx, cy, mx, my, 7)
        wb = q_sample(k, 'b4', cx, cy, nx, ny, 7)
        dd = [k.fn('fabs', k.fs(k.channel(wa, j), k.channel(wb, j))) for j in range(3)]
        k.store('zero_cost4', k.op('add', pos, QN), k.fm(k.fa(k.fa(dd[0], dd[1]), dd[2]), f(1 / 3)))
        k.e(f'  br label %after_{tag}')
        k.e(f'after_{tag}:')


def f1q_sample(k, s, i, x, y, mode='compute'):
    """F1q: pixel offsets (ox, oy) inside quarter cell (x, y) where gmv_splat / gmv_splat_w / pc_vcopy read the game
    vector. Runtime flag gflags2.y != 0 (file /data/bb_probe/f1q, default on) and depth read this frame (zflags.x): the
    nearest of depth_near's 4 samples (1 | 3, 1 | 3) of the game's depth (the same texels and the same rule as
    depth_near: reverse Z max, normal Z min, the first on a tie as torch argmax, a NaN sample never wins); else the
    cell centre (2, 2). mode 'compute' (builds without zidx): the 4 texels read here. mode 'load' (pcnet builds:
    gmv_splat / gmv_splat_w / pc_vcopy): the 2-bit index depth_near stored this frame in the zidx buffer (s['zidx'],
    V# table offset; 16 cells per dword, _f1q_store, only in mv frames) instead of the 4 depth texels. mode 'store'
    (computes, then _f1q_store) is kept for a caller with every lane active; depth_near stores via _f1q_pick /
    _f1q_store itself."""
    if not s.get('f1q'):
        return 2, 2
    g2 = k.desc(s['gtable'] + 128)
    zf = k.desc(s['zflags'])
    on = k.op('and', k.compare('ne', k.v(f'extractelement <4 x i32> {g2},i32 1'), 0),
              k.compare('ne', k.v(f'extractelement <4 x i32> {zf},i32 0'), 0), 'i1')
    k.e(f'  br i1 {on},label %f1q,label %f1q_off')
    k.e('f1q:')
    sh = k.op('shl', k.op('and', i, 15), 1)
    word = k.op('shl', k.op('lshr', i, 4), 2)
    if mode == 'load':
        zd = k.desc(s['zidx'])
        w = k.v(f'call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> {zd},i32 {word},i32 0,i32 0)')
        idx = k.op('and', k.op('lshr', w, sh), 3)
    else:
        idx = _f1q_index(k, s, x, y, zf)
    if mode == 'store':
        _f1q_store(k, s, i, idx)
    nx = k.op('or', k.op('and', k.op('shl', idx, 1), 2), 1)     # j & 1 -> x 3, else 1
    ny = k.op('or', k.op('and', idx, 2), 1)                      # j & 2 -> y 3, else 1
    k.e('  br label %f1q_join')
    k.e('f1q_off:')
    k.e('  br label %f1q_join')
    k.e('f1q_join:')
    return k.v(f'phi i32 [{nx},%f1q],[2,%f1q_off]'), k.v(f'phi i32 [{ny},%f1q],[2,%f1q_off]')


def _f1q_index(k, s, x, y, zf):
    rev = k.compare('ne', k.v(f'extractelement <4 x i32> {zf},i32 2'), 0)
    t = k.desc(s['ztex'], 8)
    vals = []
    for ox, oy in ((1, 1), (3, 1), (1, 3), (3, 3)):
        px = k.op('add', k.op('shl', x, 2), ox)
        py = k.op('add', k.op('shl', y, 2), oy)
        c = k.v(f'call <4 x float> @llvm.amdgcn.image.load.2d.v4f32.i32(i32 1,i32 {px},i32 {py},<8 x i32> {t},i32 0,i32 0)')
        vals.append(k.channel(c, 0))
    return _f1q_pick(k, rev, vals)


def _f1q_pick(k, rev, vals):
    """index of the nearest of the 4 samples: reverse Z max, normal Z min, the first on a tie, NaN never wins"""
    best, idx = f(float('-inf')), '0'
    for j, v in enumerate(vals):
        key = k.sel(rev, v, k.fs(f(0), v))               # bigger = nearer in both conventions
        if j:
            idx = k.sel(k.compare('ogt', key, best, 'float'), j, idx, 'i32')
        best = k.v(f'call float @llvm.maxnum.f32(float {best},float {key})')
    return idx


def _f1q_store(k, s, i, idx):
    """2 bits per cell, cells i & ~15 .. i | 15 in one dword at the zidx V# (every lane of the wave active)"""
    w = k.op('shl', idx, k.op('shl', k.op('and', i, 15), 1))
    for m in (1, 2, 4, 8):          # bit-mask swizzle, xor m inside the 32-lane half: OR of the 16-lane group
        w = k.op('or', w, k.v(f'call i32 @llvm.amdgcn.ds.swizzle(i32 {w},i32 {0x1f | (m << 10)})'))
    zd = k.desc(s['zidx'])
    k.e(f'  call void @llvm.amdgcn.raw.buffer.store.i32(i32 {w},<4 x i32> {zd},i32 {k.op("shl", k.op("lshr", i, 4), 2)},i32 0,i32 0)')


EMITTERS = {'depth_near': depth_near, 'depth_mbs': depth_mbs}
