"""Frame generation from the game's own motion vectors (mv_fg titles; tools/gmv_eval/gmv.py is the torch model).

The runtime dispatches these four passes instead of the net, the LK chain, depth_mbs and zero_q when the title is in
/data/bb_probe/mv_fg, gv found its velocity target and the game's depth is read this frame (depth_near runs before
them). Otherwise they are never dispatched and the generated frame is the old one exactly.

gmv_clear:   key buffer = 0.
gmv_splat:   one lane per quarter cell s of B: the game's vector at the cell centre (F1q: at the nearest depth sample,
             depth.f1q_sample; display px, current -> previous,
             i.e. B -> A, times the per-title scale) -> D in quarter cells, stored in gmv_vec; then B's cell is
             forward-splatted to the middle time (s + D / 2) on its 2x2 nearest cells with atomicMax on
             key = (near depth of s, 14 bits) << 18 | s: the nearest surface wins.
gmv_resolve: one lane per middle cell m: winner s (no key: disocclusion, the farthest key on rings 1..4, else the cell
             itself; A only) -> corrected_flow = (D / 2, -D / 2) of s; mask (weight of A) 0.5, 1 at a disocclusion,
             0 where A shows something nearer at m + D / 2 (depth A) or the A sample leaves the frame; edge guide as
             lk_mix writes it; 64 fixed sample cells write a photometric check for the CPU (gmv_stats block 0) and,
             for gvfit (classic/source/gvfit.h), the cell's own flow, the raw velocity value at its B point (block 1)
             and the own flow's photometric error (block 2).
gmv_post:    zero_weight = 0 (it shares its bytes with gmv_key, which gmv_resolve reads; f4x, before: with a4).
Table (built by build.py after the depth descriptors): gflags {on, depth A valid, scale (float bits), 0}, the
velocity T#, V#s of gmv_key / gmv_vec / gmv_mask / gmv_stats (pool memory of the skipped passes)."""
from emit import f, QW, QH, QN, q_sample
from depth import f1q_sample

DECLS = """declare i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32>,i32,i32,i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.i32(i32,<4 x i32>,i32,i32,i32 immarg)
declare i32 @llvm.amdgcn.raw.buffer.atomic.umax.i32(i32,<4 x i32>,i32,i32,i32 immarg)
declare i32 @llvm.umin.i32(i32,i32)
declare i32 @llvm.amdgcn.ds.swizzle(i32,i32 immarg)
"""
KEY_SHIFT = 18
RINGS = 4
VMAX = 1024.0       # |vector| in display px above which the cell counts as without a vector (garbage / NaN)
ZTOL = .20          # depth A nearer than the surface by more than 20 %: occluded in A


def _setup(k, s):
    k.decls = DECLS
    t = s['gtable']
    fl = k.desc(t)
    on = k.v(f'extractelement <4 x i32> {fl},i32 0')
    zuse = k.v(f'extractelement <4 x i32> {fl},i32 1')
    scale = k.cast('bitcast', k.v(f'extractelement <4 x i32> {fl},i32 2'), 'i32', 'float')
    bufs = {n: k.desc(t + 64 + 16 * j) for j, n in enumerate(('gmv_key', 'gmv_vec', 'gmv_mask', 'gmv_stats'))}
    return on, zuse, scale, bufs


def _start(k, on):
    i, x, y = k.init(QW, QH, 1, 'reset_flag', label='gate')
    good = k.compare('ne', on, 0)
    k.e(f'  br i1 {good},label %work,label %exit')
    k.e('work:')
    return i, x, y


def _ld(k, d, idx):
    return k.v(f'call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> {d},i32 {k.op("shl", idx, 2)},i32 0,i32 0)')


def _st(k, d, idx, value):
    k.e(f'  call void @llvm.amdgcn.raw.buffer.store.i32(i32 {value},<4 x i32> {d},i32 {k.op("shl", idx, 2)},i32 0,i32 0)')


def _ldf(k, d, idx):
    return k.v(f'call float @llvm.amdgcn.raw.buffer.load.f32(<4 x i32> {d},i32 {k.op("shl", idx, 2)},i32 0,i32 0)')


def _stf(k, d, idx, value):
    k.e(f'  call void @llvm.amdgcn.raw.buffer.store.f32(float {value},<4 x i32> {d},i32 {k.op("shl", idx, 2)},i32 0,i32 0)')


def gmv_clear(k, s):
    on, _, _, b = _setup(k, s)
    i, _, _ = _start(k, on)
    _st(k, b['gmv_key'], i, 0)


def _start_f1q(k, s, on):
    """_start, then the F1q sample; with a zidx buffer (pcnet builds) the index depth_near stored this frame.
    speed4: B's near depth of the cell (depth_b, the splat key) is loaded first: it does not depend on the F1q index or
    the vector, so it no longer costs a memory round trip of its own after them (same value, read before the f1q
    branch; only the load moved). Returns i, x, y, (ox, oy), the depth_b value"""
    i, x, y = _start(k, on)
    zb = k.read('depth_b', i)
    return i, x, y, f1q_sample(k, s, i, x, y, 'load' if s.get('zidx') else 'compute'), zb


def gmv_splat(k, s):
    on, _, scale, b = _setup(k, s)
    i, x, y, (ox, oy), zb = _start_f1q(k, s, on)
    t = k.desc(s['gtable'] + 32, 8)
    px = k.op('add', k.op('shl', x, 2), ox)
    py = k.op('add', k.op('shl', y, 2), oy)
    c = k.v(f'call <4 x float> @llvm.amdgcn.image.load.2d.v4f32.i32(i32 3,i32 {px},i32 {py},<8 x i32> {t},i32 0,i32 0)')
    vx, vy = k.channel(c, 0), k.channel(c, 1)
    # NaN fails both compares -> no vector
    ok = k.op('and', k.compare('olt', k.fn('fabs', vx), f(VMAX), 'float'),
              k.compare('olt', k.fn('fabs', vy), f(VMAX), 'float'), 'i1')
    q = k.fm(scale, f(.25))
    dx = k.sel(ok, k.fm(vx, q), f(0))
    dy = k.sel(ok, k.fm(vy, q), f(0))
    _stf(k, b['gmv_vec'], k.op('shl', i, 1), dx)
    _stf(k, b['gmv_vec'], k.op('add', k.op('shl', i, 1), 1), dy)
    z = k.clampf(zb, 0, 1)
    zq = k.cast('fptosi', k.fm(z, f(16382)), 'float', 'i32')
    key = k.op('or', k.op('shl', k.op('add', zq, 1), KEY_SHIFT), i)
    mx = k.fa(k.cf(x), k.fm(dx, f(.5)))
    my = k.fa(k.cf(y), k.fm(dy, f(.5)))
    # the 2x2 nearest cells (clamped far outside first so the int conversion stays defined)
    fx = k.cast('fptosi', k.fn('floor', k.clampf(mx, -8, QW + 8)), 'float', 'i32')
    fy = k.cast('fptosi', k.fn('floor', k.clampf(my, -8, QH + 8)), 'float', 'i32')
    for oy in (0, 1):
        for ox in (0, 1):
            tx, ty = k.op('add', fx, ox), k.op('add', fy, oy)
            inside = k.op('and', k.compare('ult', tx, QW), k.compare('ult', ty, QH), 'i1')
            tag = f'splat{oy}{ox}'
            k.e(f'  br i1 {inside},label %{tag},label %after_{tag}')
            k.e(f'{tag}:')
            dst = k.op('add', k.op('mul', ty, QW), tx)
            k.v(f'call i32 @llvm.amdgcn.raw.buffer.atomic.umax.i32(i32 {key},<4 x i32> {b["gmv_key"]},'
                f'i32 {k.op("shl", dst, 2)},i32 0,i32 0)')
            k.e(f'  br label %after_{tag}')
            k.e(f'after_{tag}:')


DW, DH = 1920, 1080   # display grid of the canvas (the quarter cells are 4x4 display px)


def gmv_splat_w(k, s):
    """gv_wide variant of gmv_splat (gv.h; dispatched instead of it only for a gv_wide target): the velocity target is
    a 16_16 UNORM / SNORM / FLOAT of 1/2 .. 2 x the display size. The cell centre (display px) maps onto the target
    by the T#'s own width / height (nearest texel), the value read through the T# (normalised for UNORM / SNORM) is
    decoded per axis with gwide {ax, ay, bx, by}: v = a * raw + b in display px, current -> previous (B -> A), as
    gvcal; the rest is gmv_splat."""
    on, _, _, b = _setup(k, s)
    i, x, y, (ox, oy), zb = _start_f1q(k, s, on)
    t = k.desc(s['gtable'] + 32, 8)
    wd = k.desc(s['gwide'])
    ax, ay, bx, by = (k.cast('bitcast', k.v(f'extractelement <4 x i32> {wd},i32 {j}'), 'i32', 'float') for j in range(4))
    t2 = k.v(f'extractelement <8 x i32> {t},i32 2')
    tw = k.op('add', k.op('and', t2, 16383), 1)
    th = k.op('add', k.op('and', k.op('lshr', t2, 14), 16383), 1)
    px = k.op('add', k.op('shl', x, 2), ox)
    py = k.op('add', k.op('shl', y, 2), oy)
    # nearest texel under the display pixel centre: floor((p + 0.5) * size / display), clamped to the target
    fx = k.fm(k.fa(k.cf(px), f(.5)), k.fm(k.cf(tw), f(1 / DW)))
    fy = k.fm(k.fa(k.cf(py), f(.5)), k.fm(k.cf(th), f(1 / DH)))
    tx = k.clip(k.cast('fptosi', k.fn('floor', fx), 'float', 'i32'), 0, k.op('sub', tw, 1))
    ty = k.clip(k.cast('fptosi', k.fn('floor', fy), 'float', 'i32'), 0, k.op('sub', th, 1))
    c = k.v(f'call <4 x float> @llvm.amdgcn.image.load.2d.v4f32.i32(i32 3,i32 {tx},i32 {ty},<8 x i32> {t},i32 0,i32 0)')
    vx = k.fa(k.fm(k.channel(c, 0), ax), bx)
    vy = k.fa(k.fm(k.channel(c, 1), ay), by)
    # NaN fails both compares -> no vector
    ok = k.op('and', k.compare('olt', k.fn('fabs', vx), f(VMAX), 'float'),
              k.compare('olt', k.fn('fabs', vy), f(VMAX), 'float'), 'i1')
    dx = k.sel(ok, k.fm(vx, f(.25)), f(0))
    dy = k.sel(ok, k.fm(vy, f(.25)), f(0))
    _stf(k, b['gmv_vec'], k.op('shl', i, 1), dx)
    _stf(k, b['gmv_vec'], k.op('add', k.op('shl', i, 1), 1), dy)
    z = k.clampf(zb, 0, 1)
    zq = k.cast('fptosi', k.fm(z, f(16382)), 'float', 'i32')
    key = k.op('or', k.op('shl', k.op('add', zq, 1), KEY_SHIFT), i)
    mx = k.fa(k.cf(x), k.fm(dx, f(.5)))
    my = k.fa(k.cf(y), k.fm(dy, f(.5)))
    fx = k.cast('fptosi', k.fn('floor', k.clampf(mx, -8, QW + 8)), 'float', 'i32')
    fy = k.cast('fptosi', k.fn('floor', k.clampf(my, -8, QH + 8)), 'float', 'i32')
    for oy in (0, 1):
        for ox in (0, 1):
            ttx, tty = k.op('add', fx, ox), k.op('add', fy, oy)
            inside = k.op('and', k.compare('ult', ttx, QW), k.compare('ult', tty, QH), 'i1')
            tag = f'splat{oy}{ox}'
            k.e(f'  br i1 {inside},label %{tag},label %after_{tag}')
            k.e(f'{tag}:')
            dst = k.op('add', k.op('mul', tty, QW), ttx)
            k.v(f'call i32 @llvm.amdgcn.raw.buffer.atomic.umax.i32(i32 {key},<4 x i32> {b["gmv_key"]},'
                f'i32 {k.op("shl", dst, 2)},i32 0,i32 0)')
            k.e(f'  br label %after_{tag}')
            k.e(f'after_{tag}:')


def gmv_resolve(k, s):
    on, zuse, _, b = _setup(k, s)
    i, x, y = _start(k, on)
    g2 = k.desc(s['gtable'] + 128)
    gfix = k.compare('ne', k.op('and', k.v(f'extractelement <4 x i32> {g2},i32 0'), 128), 0)
    kd = b['gmv_key']
    key = _ld(k, kd, i)
    hole = k.compare('eq', key, 0)
    k.e(f'  br i1 {hole},label %fill,label %have')
    k.e('fill:')
    # disocclusion: the farthest (smallest non-zero) key on rings 1..RINGS, 8 directions
    best = '-1'
    for r in range(1, RINGS + 1):
        for dy in (-r, 0, r):
            for dx in (-r, 0, r):
                if dx == 0 and dy == 0:
                    continue
                xx, yy = k.op('add', x, dx), k.op('add', y, dy)
                inside = k.op('and', k.compare('ult', xx, QW), k.compare('ult', yy, QH), 'i1')
                p = k.op('add', k.op('mul', k.clip(yy, 0, QH - 1), QW), k.clip(xx, 0, QW - 1))
                n = _ld(k, kd, p)
                n = k.sel(k.op('and', inside, k.compare('ne', n, 0), 'i1'), n, '-1', 'i32')
                best = k.v(f'call i32 @llvm.umin.i32(i32 {best},i32 {n})')
    found = k.compare('ne', best, '-1')
    fkey = k.sel(found, best, i, 'i32')                           # nothing near: the cell's own vector
    k.e('  br label %have_join')
    k.e('have:')
    k.e('  br label %have_join')
    k.e('have_join:')
    wkey = k.v(f'phi i32 [{fkey},%fill],[{key},%have]')
    is_hole = k.v('phi i1 [true,%fill],[false,%have]')
    src = k.v(f'call i32 @llvm.umin.i32(i32 {k.op("and", wkey, (1 << KEY_SHIFT) - 1)},i32 {QN - 1})')
    dx0 = _ldf(k, b['gmv_vec'], k.op('shl', src, 1))
    dy0 = _ldf(k, b['gmv_vec'], k.op('add', k.op('shl', src, 1), 1))
    run_h = k.op('and', is_hole, gfix, 'i1')
    k.e(f'  br i1 {run_h},label %hole_gf,label %hole_gf_done')
    k.e('hole_gf:')
    # Bit-7 border-hole fixed-point inversion (s + D(s)/2 = m): when a fast near slanted plane exits frame B,
    # gmv_splat leaves key==0 beyond the projected B edge; after RINGS=4, fkey=i would jump discontinuously to
    # the cell's slower own vector D(m). 4-step clamped inversion converges onto the B border cell when the
    # trajectory truly exits frame B (is_border), eliminating the diagonal/horizontal seam & top-edge notch
    # while leaving interior disocclusion holes (which stay inside frame B) untouched.
    fx0, fy0 = k.cf(x), k.cf(y)
    vx_i = _ldf(k, b['gmv_vec'], k.op('shl', i, 1))
    vy_i = _ldf(k, b['gmv_vec'], k.op('add', k.op('shl', i, 1), 1))
    for _ in range(4):
        rx_i = k.fs(fx0, k.fm(vx_i, f(.5)))
        ry_i = k.fs(fy0, k.fm(vy_i, f(.5)))
        cx_i = k.clip(k.cast('fptosi', k.fn('floor', k.fa(k.clampf(rx_i, -1, QW), f(.5))), 'float', 'i32'), 0, QW - 1)
        cy_i = k.clip(k.cast('fptosi', k.fn('floor', k.fa(k.clampf(ry_i, -1, QH), f(.5))), 'float', 'i32'), 0, QH - 1)
        q_i = k.op('add', k.op('mul', cy_i, QW), cx_i)
        vx_i = _ldf(k, b['gmv_vec'], k.op('shl', q_i, 1))
        vy_i = _ldf(k, b['gmv_vec'], k.op('add', k.op('shl', q_i, 1), 1))
    rx_f = k.fs(fx0, k.fm(vx_i, f(.5)))
    ry_f = k.fs(fy0, k.fm(vy_i, f(.5)))
    bo = k.op('or', k.compare('olt', rx_f, f(-.5), 'float'), k.compare('ogt', rx_f, f(QW - .5), 'float'), 'i1')
    bo = k.op('or', bo, k.compare('olt', ry_f, f(-.5), 'float'), 'i1')
    bo = k.op('or', bo, k.compare('ogt', ry_f, f(QH - .5), 'float'), 'i1')
    dx_h = k.sel(bo, vx_i, dx0)
    dy_h = k.sel(bo, vy_i, dy0)
    k.e('  br label %hole_gf_done')
    k.e('hole_gf_done:')
    dx = k.v(f'phi float [{dx0},%have_join],[{dx_h},%hole_gf]')
    dy = k.v(f'phi float [{dy0},%have_join],[{dy_h},%hole_gf]')
    ax, ay = k.fm(dx, f(.5)), k.fm(dy, f(.5))                     # middle -> A
    bx, by = k.fs(f(0), ax), k.fs(f(0), ay)                       # middle -> B
    # the cell's own flow before this pass overwrites it (gmv_stats blocks 1-2 for gvfit): in the shadow the net order
    # wrote it for screen_gather; in mv order it is the previous frame's game flow (the CPU uses it only in the shadow)
    cf = k.vd('corrected_flow')
    # speed3: only the 64 sample cells read it (2 MB of loads per frame before), still before the store below
    rx, ry = k.op('sub', x, 7), k.op('sub', y, 5)
    sx, sy = k.op('udiv', rx, 59), k.op('udiv', ry, 33)
    on_grid = k.op('and', k.compare('eq', k.op('urem', rx, 59), 0), k.compare('eq', k.op('urem', ry, 33), 0), 'i1')
    on_grid = k.op('and', on_grid, k.op('and', k.compare('ult', rx, 8 * 59), k.compare('ult', ry, 8 * 33), 'i1'), 'i1')
    k.e('  br label %own_pre')
    k.e('own_pre:')
    k.e(f'  br i1 {on_grid},label %own_ld,label %own_done')
    k.e('own_ld:')
    if k.buffers['corrected_flow'].itemsize == 2:      # lowbit (graph.LOWBIT): FP16, same element index
        own_l = [k.read('corrected_flow', k.op('add', k.op('shl', i, 2), c)) for c in range(4)]
    else:
        own_l = [_ldf(k, cf, k.op('add', k.op('shl', i, 2), c)) for c in range(4)]
    k.e('  br label %own_done')
    k.e('own_done:')
    own = [k.v(f'phi float [{v},%own_ld],[0.0,%own_pre]') for v in own_l]
    pax, pay = k.fa(k.cf(x), ax), k.fa(k.cf(y), ay)
    pbx, pby = k.fa(k.cf(x), bx), k.fa(k.cf(y), by)

    def outside(px, py):
        o = k.op('or', k.compare('olt', px, f(-.5), 'float'), k.compare('ogt', px, f(QW - .5), 'float'), 'i1')
        o = k.op('or', o, k.compare('olt', py, f(-.5), 'float'), 'i1')
        return k.op('or', o, k.compare('ogt', py, f(QH - .5), 'float'), 'i1')
    a_out, b_out = outside(pax, pay), outside(pbx, pby)
    # A side: depth A at the A sample vs the surface's depth in B (both 'near' values, bigger = nearer)
    ix = k.clip(k.cast('fptosi', k.fn('floor', k.fa(k.clampf(pax, -1, QW), f(.5))), 'float', 'i32'), 0, QW - 1)
    iy = k.clip(k.cast('fptosi', k.fn('floor', k.fa(k.clampf(pay, -1, QH), f(.5))), 'float', 'i32'), 0, QH - 1)
    za = k.read('depth_a', k.op('add', k.op('mul', iy, QW), ix))
    zs = k.read('depth_b', src)
    zlim = k.fa(k.fm(zs, f(1 + ZTOL)), f(1e-4))
    zuse_on = k.compare('ne', zuse, 0)
    not_hole = k.op('xor', is_hole, 'true', 'i1')
    nearer_old = k.compare('ogt', za, zlim, 'float')
    occl_old = k.op('and', k.op('and', nearer_old, zuse_on, 'i1'), not_hole, 'i1')
    m_old = k.sel(is_hole, f(1), f(.5))
    m_old = k.sel(occl_old, f(0), m_old)
    k.e(f'  br i1 {gfix},label %occl_gf,label %occl_done')
    k.e('occl_gf:')
    # Bit-7 symmetric A+B occlusion with +-1 quarter-cell cross footprint: eliminates bilinear gmv_mask leak
    # on A-occluded edges and unchecked B-side hero silhouettes (thin contour line at +v/2).
    def zany_nearer(buf_name, cx, cy, init_near=None):
        hit = init_near if init_near is not None else k.compare('ogt', k.read(buf_name, k.op('add', k.op('mul', cy, QW), cx)), zlim, 'float')
        for ox, oy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nx = k.clip(k.op('add', cx, ox), 0, QW - 1)
            ny = k.clip(k.op('add', cy, oy), 0, QH - 1)
            hit = k.op('or', hit, k.compare('ogt', k.read(buf_name, k.op('add', k.op('mul', ny, QW), nx)), zlim, 'float'), 'i1')
        return hit
    near_a = zany_nearer('depth_a', ix, iy, nearer_old)
    jbx = k.clip(k.cast('fptosi', k.fn('floor', k.fa(k.clampf(pbx, -1, QW), f(.5))), 'float', 'i32'), 0, QW - 1)
    jby = k.clip(k.cast('fptosi', k.fn('floor', k.fa(k.clampf(pby, -1, QH), f(.5))), 'float', 'i32'), 0, QH - 1)
    near_b = zany_nearer('depth_b', jbx, jby)
    occl_a = k.op('and', k.op('and', near_a, zuse_on, 'i1'), not_hole, 'i1')
    occl_b = k.op('and', near_b, not_hole, 'i1')
    m_gf = k.sel(is_hole, f(1), f(.5))
    m_gf = k.sel(occl_b, f(1), m_gf)
    m_gf = k.sel(occl_a, f(0), m_gf)
    k.e('  br label %occl_done')
    k.e('occl_done:')
    m = k.v(f'phi float [{m_old},%own_done],[{m_gf},%occl_gf]')
    m = k.sel(b_out, f(1), m)
    m = k.sel(a_out, f(0), m)
    k.store_vector('corrected_flow', i, [ax, ay, bx, by])
    _stf(k, b['gmv_mask'], i, m)
    aa = k.tex('a4', x, y)
    bb = k.tex('b4', x, y)
    if s.get('edge_history'):
        la = k.gray([k.channel(aa, c) for c in range(3)])
        # Unboosted 3x3 stride-1 (12x12 px) local contrast score in the unused 4th channel of edge_guide4:
        # 0 on flat moving sky (immune to still_history4 boost), 1 on HUD icons / subtitles / edges.
        def sc_body(it, acc):
            sx = k.op('sub', k.op('urem', it, 3), 1)
            sy = k.op('sub', k.op('udiv', it, 3), 1)
            px = k.clip(k.op('add', x, sx), 0, QW - 1)
            py = k.clip(k.op('add', y, sy), 0, QH - 1)
            ta = k.tex('a4', px, py, mask=7)
            va = k.gray([k.channel(ta, c) for c in range(3)])
            vb = k.channel(k.tex('b4', px, py, mask=15), 3)
            return [k.fa(acc[0], va), k.fa(acc[1], vb), k.fa(acc[2], k.fm(va, va)), k.fa(acc[3], k.fm(vb, vb))]
        s4 = k.accumulate('stat_c', 9, [f(0)] * 4, sc_body)
        ma, mb, saa, sbb = [k.fm(v, f(1 / 9)) for v in s4]
        vaa = _max(k, k.fs(saa, k.fm(ma, ma)), f(0))
        vbb = _max(k, k.fs(sbb, k.fm(mb, mb)), f(0))
        sc_con = _sat(k, k.fm(k.fs(_min(k, k.fn('sqrt', vaa), k.fn('sqrt', vbb)), f(.008)), f(1 / .020)))
        k.store_vector('edge_guide4', i, [la, k.channel(bb, 3), m, sc_con])
    # photometric check on 64 fixed cells (x = 7 + 59 j, y = 5 + 33 j, as canvas_depth_plausible)
    k.e(f'  br i1 {on_grid},label %stat,label %exit')
    k.e('stat:')

    def mad(p, q):
        d = [k.fn('fabs', k.fs(k.channel(p, c), k.channel(q, c))) for c in range(3)]
        return k.fm(k.fa(k.fa(d[0], d[1]), d[2]), f(1 / 3))
    wa = q_sample(k, 'a4', x, y, ax, ay, 7)
    wb = q_sample(k, 'b4', x, y, bx, by, 7)
    ab = q_sample(k, 'a4', x, y, bx, by, 7)
    ba = q_sample(k, 'b4', x, y, ax, ay, 7)
    es = k.fm(k.fa(mad(ab, wb), mad(wa, ba)), f(.5))
    j = k.op('add', k.op('shl', sy, 3), sx)
    base = k.op('shl', j, 2)
    mag = k.v(f'call float @llvm.maxnum.f32(float {k.fn("fabs", dx)},float {k.fn("fabs", dy)})')
    for c, v in enumerate([mad(wa, wb), mad(aa, bb), mag, m]):
        _stf(k, b['gmv_stats'], k.op('add', base, c), v)
    # gvfit (classic/source/gvfit.h): block 1 {own flow B -> A (display px), the raw velocity value at the B point of
    # the own flow, read through the T# before any decode}, block 2 {|A(x + own fA) - B(x + own fB)|, 0, 0, 0}
    ofx = k.fm(k.fs(own[0], own[2]), f(4))
    ofy = k.fm(k.fs(own[1], own[3]), f(4))
    oa = q_sample(k, 'a4', x, y, own[0], own[1], 7)
    ob = q_sample(k, 'b4', x, y, own[2], own[3], 7)
    t = k.desc(s['gtable'] + 32, 8)
    t2 = k.v(f'extractelement <8 x i32> {t},i32 2')
    tw = k.op('add', k.op('and', t2, 16383), 1)
    th = k.op('add', k.op('and', k.op('lshr', t2, 14), 16383), 1)
    # B point in display px (cell centre + own middle -> B), clamped first so the int conversion stays defined; the
    # nearest texel as gmv_splat_w maps it (display size: the pixel itself)
    bpx = k.clampf(k.fa(k.cf(k.op('add', k.op('shl', x, 2), 2)), k.fm(own[2], f(4))), -64, DW + 64)
    bpy = k.clampf(k.fa(k.cf(k.op('add', k.op('shl', y, 2), 2)), k.fm(own[3], f(4))), -64, DH + 64)
    tx = k.clip(k.cast('fptosi', k.fn('floor', k.fm(k.fa(bpx, f(.5)), k.fm(k.cf(tw), f(1 / DW)))), 'float', 'i32'), 0,
                k.op('sub', tw, 1))
    ty = k.clip(k.cast('fptosi', k.fn('floor', k.fm(k.fa(bpy, f(.5)), k.fm(k.cf(th), f(1 / DH)))), 'float', 'i32'), 0,
                k.op('sub', th, 1))
    raw = k.v(f'call <4 x float> @llvm.amdgcn.image.load.2d.v4f32.i32(i32 3,i32 {tx},i32 {ty},<8 x i32> {t},i32 0,i32 0)')
    b1 = k.op('add', base, 256)
    for c, v in enumerate([ofx, ofy, k.channel(raw, 0), k.channel(raw, 1)]):
        _stf(k, b['gmv_stats'], k.op('add', b1, c), v)
    b2 = k.op('add', base, 512)
    for c, v in enumerate([mad(oa, ob), es, f(1), f(0)]):
        _stf(k, b['gmv_stats'], k.op('add', b2, c), v)


def gmv_post(k, s):
    on, _, _, _ = _setup(k, s)
    i, _, _ = _start(k, on)
    k.store('zero_weight', i, f(0))


# inputs of screen_gather (graph.py): gmv_gather declares none, so no buffer's live range (and offset) changes
GATHER_INPUTS = ('corrected_flow', 'masktex', 'protect4', 'edge_guide4', 'zero_weight', 'reset_flag')
FG_CELLS = 2        # v2.36 hasfg is a 16 px block flag: a near depth layer within +-2 quarter cells (8 px)


def _sat(k, v):
    return k.clampf(v, 0, 1)


def _max(k, a, b):
    return k.v(f'call float @llvm.maxnum.f32(float {a},float {b})')


def _min(k, a, b):
    return k.v(f'call float @llvm.minnum.f32(float {a},float {b})')


def _sum3(k, c):
    return k.fa(k.fa(c[0], c[1]), c[2])


def hud236(k, s, x, y, d, mov):
    """v2.36 warp8 inline static HUD / crosshair / subtitle guard (warp8.ll 1192-1231) and the hud-file rectangle or
    circle (1396-1434) on the gather's colour. v2.36 names: sp = A(x), sc = B(x) (point loads), es = diff3_k(sp, sc),
    mov = the motion-compensated colour, stat = the static colour, dl_s = sum3(stat) - sum3(mov), pos_c = white or
    one channel brighter than mov, vmg = |interpolated vector| (L1, 1080p px), spr = spread of the 4 block vectors
    around the pixel. Here the vectors are the game's (corrected_flow, middle -> A, quarter cells x 4 = 1080p px),
    spr over the 4 quarter cells around the pixel; stat = (A + B) / 2 where A ~ B, B where they start to differ
    (the guard is gone at es >= .08 anyway); hasfg = a nearer depth layer within FG_CELLS (game depth, v2.36 used its
    foreground block flag). The wire-foliage kill has no counterpart (that flag came from warp8's own block search).
    w_hud = sat(2 (vmg + spr)) sat(32 (.08 - es)) sat(64 pos_c) sat(25 (dl_s - .05)), 0 on hasfg; out = lerp(mov,
    stat, w_hud). Hud file (gflags.w, 8 px units, v2.36 packing): inside the rectangle / circle out = B(x)."""
    fl = k.desc(s['gtable'])
    hudw = k.v(f'extractelement <4 x i32> {fl},i32 3')
    a = k.tex('a', x, y, mask=7)
    b = k.tex('b', x, y, mask=7)
    sp = [k.channel(a, c) for c in range(3)]
    sc = [k.channel(b, c) for c in range(3)]
    # diff3_k (warp8.ll 452)
    l_hi = _sum3(k, [_max(k, p, q) for p, q in zip(sp, sc)])
    l_lo = _sum3(k, [_min(k, p, q) for p, q in zip(sp, sc)])
    ex_hi = _max(k, k.fs(l_hi, f(1.95)), f(0))
    ex_lo = _max(k, k.fs(l_lo, f(.90)), f(0))
    den = k.fa(f(1), k.fa(k.fm(ex_hi, f(1.25)), k.fm(ex_lo, f(.75))))
    es = k.fm(k.fs(l_hi, l_lo), k.fn('amdgcn.rcp', den))
    kb = _sat(k, k.fm(k.fs(es, f(.02)), f(1 / .03)))
    stat = [k.lerp(k.fm(k.fa(p, q), f(.5)), q, kb) for p, q in zip(sp, sc)]
    l_stat = _sum3(k, stat)
    dl_s = k.fs(l_stat, _sum3(k, mov))
    dsm = [k.fs(p, q) for p, q in zip(stat, mov)]
    mx_ch = _max(k, _max(k, dsm[0], dsm[1]), dsm[2])
    ch_ex = k.fs(k.fs(k.fm(mx_ch, f(3)), dl_s), f(.60))
    wh_ex = k.fs(l_stat, f(2.56))
    pos_c = _max(k, wh_ex, ch_ex)
    w_he = _sat(k, k.fm(k.fs(f(.08), es), f(32)))
    w_hc = _sat(k, k.fm(pos_c, f(64)))
    w_nd = _sat(k, k.fm(k.fs(dl_s, f(.05)), f(25)))
    pre = k.fm(k.fm(w_he, w_hc), w_nd)
    vmg = k.fm(k.fa(k.fn('fabs', d[0]), k.fn('fabs', d[1])), f(4))
    k.e('  br label %hud236_pre')
    k.e('hud236_pre:')
    fire = k.compare('ogt', pre, f(0), 'float')
    if s.get('_hudflag') is not None:      # runtime flag (gflags2 bit 3): v2.36 guard + hud file off
        fire = k.op('and', fire, s['_hudflag'], 'i1')
    k.e(f'  br i1 {fire},label %hud236,label %hud236_done')
    k.e('hud236:')
    # spr: spread of the 4 quarter-cell vectors around the pixel (the bilinear sampler's cells)
    qx = k.fs(k.fm(k.cf(x), f(.25)), f(.375))
    qy = k.fs(k.fm(k.cf(y), f(.25)), f(.375))
    ix = k.cast('fptosi', k.fn('floor', qx), 'float', 'i32')
    iy = k.cast('fptosi', k.fn('floor', qy), 'float', 'i32')
    vx, vy = [], []
    for sx, sy in ((0, 0), (1, 0), (0, 1), (1, 1)):
        px = k.clip(k.op('add', ix, sx), 0, QW - 1)
        py = k.clip(k.op('add', iy, sy), 0, QH - 1)
        c = k.tex('corrected', px, py, mask=3)
        vx.append(k.channel(c, 0))
        vy.append(k.channel(c, 1))
    def spread(v):
        return k.fs(_max(k, _max(k, v[0], v[1]), _max(k, v[2], v[3])), _min(k, _min(k, v[0], v[1]), _min(k, v[2], v[3])))
    spr = k.fm(_max(k, spread(vx), spread(vy)), f(4))
    w_hv = _sat(k, k.fm(k.fa(vmg, spr), f(2)))
    # hasfg: a nearer game-depth layer within +-FG_CELLS cells (near depth: bigger = nearer)
    cx, cy = k.clip(ix, 0, QW - 1), k.clip(iy, 0, QH - 1)
    zs = []
    for ox, oy in ((0, 0), (-FG_CELLS, -FG_CELLS), (FG_CELLS, -FG_CELLS), (-FG_CELLS, FG_CELLS), (FG_CELLS, FG_CELLS)):
        px = k.clip(k.op('add', cx, ox), 0, QW - 1)
        py = k.clip(k.op('add', cy, oy), 0, QH - 1)
        zs.append(k.read('depth_b', k.op('add', k.op('mul', py, QW), px)))
    zmax = _max(k, _max(k, _max(k, zs[0], zs[1]), _max(k, zs[2], zs[3])), zs[4])
    zmin = _min(k, _min(k, _min(k, zs[0], zs[1]), _min(k, zs[2], zs[3])), zs[4])
    hasfg = k.compare('ogt', zmax, k.fa(k.fm(zmin, f(1 + ZTOL)), f(1e-4)), 'float')
    w_hud = k.sel(hasfg, f(0), k.fm(pre, w_hv))
    guarded = [k.lerp(m, t, w_hud) for m, t in zip(mov, stat)]
    k.e('  br label %hud236_done')
    k.e('hud236_done:')
    out = [k.v(f'phi float [{m},%hud236_pre],[{g},%hud236]') for m, g in zip(mov, guarded)]
    # hud file rectangle / circle (uniform: skipped when no hud file)
    hnz = k.compare('ne', hudw, 0)
    if s.get('_hudflag') is not None:
        hnz = k.op('and', hnz, s['_hudflag'], 'i1')
    k.e(f'  br i1 {hnz},label %hud_rect,label %hud_rect_done')
    k.e('hud_rect:')
    hb = [k.op('and', k.op('lshr', hudw, 8 * j), 255) for j in range(4)]
    hx0, hy0, hx1, hy1 = [k.op('shl', v, 3) for v in hb]
    inx = k.op('and', k.compare('uge', x, hx0), k.compare('ult', x, hx1), 'i1')
    iny = k.op('and', k.compare('uge', y, hy0), k.compare('ult', y, hy1), 'i1')
    inr = k.op('and', inx, iny, 'i1')
    cdx, cdy = k.op('sub', x, hx0), k.op('sub', y, hy0)
    cd2 = k.op('add', k.op('mul', cdx, cdx), k.op('mul', cdy, cdy))
    cin = k.compare('ule', cd2, k.op('mul', hx1, hx1))
    inside = k.v(f'select i1 {k.compare("eq", hy1, 0)},i1 {cin},i1 {inr}')
    rect = [k.sel(inside, q, m) for q, m in zip(sc, out)]
    k.e('  br label %hud_rect_done')
    k.e('hud_rect_done:')
    return [k.v(f'phi float [{m},%hud236_done],[{r},%hud_rect]') for m, r in zip(out, rect)]


def gmv_gather(k, s):
    """screen_gather (emit.gather, same textures and inputs) + the v2.36 HUD guard; dispatched instead of it in mv mode"""
    from emit import gather
    sd = dict(s, inputs=list(GATHER_INPUTS))
    gather(k, sd, post=lambda k_, s_, x, y, d, o: hud236(k_, sd, x, y, d, o))


EMITTERS = {'gmv_clear': gmv_clear, 'gmv_splat': gmv_splat, 'gmv_resolve': gmv_resolve, 'gmv_post': gmv_post,
            'gmv_gather': gmv_gather, 'gmv_splat_w': gmv_splat_w}
PASSES = ('gmv_clear', 'gmv_splat', 'gmv_resolve', 'gmv_post', 'gmv_gather')
# passes the runtime keeps in mv mode (by name, in schedule order), the gmv passes go after depth_near
KEEP = ('box8', 'tiles32', 'hist32', 'cut_pause', 'hud', 'hud_anchor', 'depth_near')
TAIL = ('retain_b',)
