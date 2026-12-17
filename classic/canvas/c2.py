"""C2 non-vector mode (R1 canvas field + tprior + N7 flat-depth blender + bilinear/bicubic out).

Dispatched only when /data/bb_probe/c2_nonvec is active on a non-vector frame (g_cv_lite < 3, !mvmode).
Reuses box8..cut_pause, canvas_resize..lk_mix (R1 weights streamed from /data/bb_probe/c2_r1.fp16),
pc_l1..pc_l5 (shared ISA, N7 weights via CV_PC_WB -> pc_wb_c2), and retain_b.

Passes specific to C2:
  c2_tp_cost (quarter) warm only: carry qf_prev -> tp_qt, warp(a4,b4) pixel costs (p0, pt) -> tp_pix
  c2_tp_pick (quarter) warm only: 5x5 box cost (ct < 0.8 c0), 3x3 majority (> 4/9) -> corrected_flow (qf)
  c2_anchor  (quarter) vB_q = anchor_later(qf) -> cellstat; vA_q = anchor_later(qf_prev) warm else vB_q -> vprev;
                       zeroes key_b, key_a
  c2_splat   (quarter) saves qf -> qfp_a/bx/by; forward-splats vB_q -> key_b and -vA_q -> key_a (flat zq = 8191)
  c2_resolve (quarter) resolves B/A splat winners (rings 1..4 umin on holes, else self) -> corrected_flow, src_ba
  c2_feat    (quarter) 8 checkerboard pixels/cell, bilinear q8 candidates, 30 non-zero N7 features (30..44 = 0
                       folded), l0 + relu -> h0a, h0b
  c2_vb      (quarter) restores vB_q = anchor_later(qfp_*) into cellstat after pc_l1..pc_l5 used h1
  c2_cf      (quarter) restores RGBA32F corrected_flow from src_ba, cellstat (vB_q) and vprev (vA_q)
  c2_out     (full)    bilinear logits, softmax, runtime bilinear (default) or Keys a=-0.75 bicubic blend -> mid
"""
import json
from pathlib import Path
from emit import f, QW, QH, QN, TEXTURES, q_sample
from gmv import KEY_SHIFT, RINGS, VMAX
import pcnet as PC

FW, FH = PC.FW, PC.FH
INF = PC.INF
WEIGHTS = Path(__file__).resolve().parent / 'c2_n7_weights.json'

PASSES = ('c2_tp_cost', 'c2_tp_pick', 'c2_anchor', 'c2_splat', 'c2_resolve',
          'c2_feat', 'c2_vb', 'c2_cf', 'c2_out')

# C2-private V#s at ctable + 16 * j: (pool_offset_or_tag, bytes, persistent)
# 'depth_a' tag resolves to buffers['depth_a'].offset (contiguous 524,288 B tail [depth_a..pool_end)).
C2_VBUF_SPEC = (
    ('qfp_a', 3538944, QN * 8, True),      # FP32 x 2: qf_prev[0:2] (in skipped protect4)
    ('qfp_bx', 9840640, QN * 4, True),     # FP32: qf_prev[2] (in skipped previous_static4 + still_history4)
    ('qfp_by', 'depth_a', QN * 4, True),   # FP32: qf_prev[3] (in skipped depth_a + depth_b)
    ('tp_pix', 2073600, QN * 8, False),    # FP32 x 2: (p0, pt) for tprior box5
    ('tp_qt', 6718464, QN * 16, False),    # FP32 x 4: carried qt
    ('key_b', 7755264, QN * 4, False),     # u32 splat keys for B
    ('key_a', 8273664, QN * 4, False),     # u32 splat keys for A
)

# 14 entries matching PC.PC_BUFFERS order so pc_l1..pc_l5 share identical V# slots at ptable + 128 + 16 * j.
C2_PC_BUF = (
    ('vprev', 9316352, QN * 4, False),         # FP16 x 2: vA_q (written each frame by c2_anchor)
    ('cellstat', 2073600, QN * 8, False),      # FP32 x 2: vB_q
    ('nbr', 4644864, QN * 8, False),           # u32 x 2: src_ba (winner src | hole<<31 for B, A)
    ('h0a', 5681664, QN * 2 * 4, False),       # FP16 x 4: h0 ch 0..3
    ('h0b', 6718464, QN * 2 * 8, False),       # FP16 x 8: h0 ch 4..11
    ('h1', 0, QN * 2 * 12, False),             # FP16 x 12: h1 / g
    ('e0', 5681664, PC.EN * 2 * 12, False),
    ('e1', 6718464, PC.EN * 2 * 16, False),
    ('e2', 5681664, PC.EN * 2 * 16, False),
    ('u', 6718464, PC.EN * 2 * 12, False),
    ('lg0', 5681664, QN * 8, False),           # RGBA16F logit textures
    ('lg1', 6718464, QN * 8, False),
    ('lg2', 7755264, QN * 8, False),
    ('zidx', 10749952, QN // 16 * 4, False),   # unused in C2
)

C2_USES = {
    'c2_tp_cost': ('corrected_flow', 'a4', 'b4', 'reset_flag', 'c2:qfp_a', 'c2:qfp_bx', 'c2:qfp_by',
                   'c2:tp_pix', 'c2:tp_qt'),
    'c2_tp_pick': ('corrected_flow', 'reset_flag', 'c2:tp_pix', 'c2:tp_qt'),
    'c2_anchor': ('corrected_flow', 'reset_flag', 'c2:qfp_a', 'c2:qfp_bx', 'c2:qfp_by',
                  'pc:cellstat', 'pc:vprev', 'c2:key_b', 'c2:key_a'),
    'c2_splat': ('corrected_flow', 'reset_flag', 'pc:cellstat', 'pc:vprev',
                 'c2:qfp_a', 'c2:qfp_bx', 'c2:qfp_by', 'c2:key_b', 'c2:key_a'),
    'c2_resolve': ('corrected_flow', 'reset_flag', 'c2:key_b', 'c2:key_a',
                   'pc:cellstat', 'pc:vprev', 'pc:nbr'),
    'c2_feat': ('corrected_flow', 'reset_flag', 'pc:cellstat', 'pc:vprev', 'pc:nbr',
                'pc:h0a', 'pc:h0b'),
    'pc_l1': ('reset_flag', 'pc:h0a', 'pc:h0b', 'pc:h1'),
    'pc_pool': ('reset_flag', 'pc:h1', 'pc:e0'),
    'pc_d1': ('reset_flag', 'pc:e0', 'pc:e1'),
    'pc_d2': ('reset_flag', 'pc:e1', 'pc:e2'),
    'pc_d3': ('reset_flag', 'pc:e2', 'pc:u'),
    'pc_l5a': ('reset_flag', 'pc:h1', 'pc:u'),
    'pc_l5': ('reset_flag', 'pc:h1', 'pc:lg0', 'pc:lg1', 'pc:lg2'),
    'c2_vb': ('reset_flag', 'c2:qfp_a', 'c2:qfp_bx', 'c2:qfp_by', 'pc:cellstat'),
    'c2_cf': ('corrected_flow', 'reset_flag', 'pc:nbr', 'pc:cellstat', 'pc:vprev'),
    'c2_out': ('corrected_flow', 'reset_flag', 'pc:cellstat', 'pc:vprev',
               'pc:lg0', 'pc:lg1', 'pc:lg2'),
}

_CW = None


def c2_weights():
    global _CW
    if _CW is None:
        _CW = json.loads(WEIGHTS.read_text())
    return _CW


def pack_c2_wb():
    return PC.pack_pc_wb(c2_weights())


def c2_vbuf(buffers, pool):
    out = []
    for name, off, sz, keep in C2_VBUF_SPEC:
        actual = buffers['depth_a'].offset if off == 'depth_a' else off
        assert actual + sz <= pool, (name, actual, sz, pool)
        out.append((name, actual, sz, keep))
    return out


def c2_order(steps):
    """C2 dispatch order: box8..cut_pause, canvas_resize..lk_mix, c2_tp..c2_feat, pc_l1..pc_l5, c2_vb..c2_out, retain_b."""
    names = [s['name'] for s in steps]
    skip = {'hud_anchor', 'hud', 'depth_near', 'depth_mbs', 'zero_q', 'screen_gather'}
    base_end = names.index('retain_b')
    order = [i for i in range(base_end) if names[i] not in skip]
    assert names[order[0]] == 'box8' and names[order[-1]] == 'lk_mix', (names[order[0]], names[order[-1]])
    order += [names.index(n) for n in ('c2_tp_cost', 'c2_tp_pick', 'c2_anchor', 'c2_splat', 'c2_resolve', 'c2_feat')]
    order += [names.index(n) for n in ('pc_l1', 'pc_pool', 'pc_d1', 'pc_d2', 'pc_d3', 'pc_l5a', 'pc_l5')]
    order += [names.index(n) for n in ('c2_vb', 'c2_cf', 'c2_out')]
    order.append(base_end)
    return order


def check_c2_layout(buffers, steps, work, pool):
    """Verify byte-range disjointness within every C2 pass and across all live spans + persistent buffers in c2_order."""
    order = c2_order(steps)
    vbuf = c2_vbuf(buffers, pool)
    reg = {}
    persistent = set()
    for k, b in buffers.items():
        if k in ('weights', 'depth_a', 'depth_b'):
            continue
        reg[k] = (b.offset, b.size)
    # Graph buffers persistent in c2_order (previous_static4 and still_history4 belong to skipped hud_anchor/gather).
    for k in ('encode_0_3_float', 'reset_flag', 'zero_evidence4'):
        if k in reg:
            persistent.add(k)
    for name, off, sz, keep in vbuf:
        tag = f'c2:{name}'
        reg[tag] = (off, sz)
        if keep:
            persistent.add(tag)
    for name, off, sz, keep in C2_PC_BUF:
        assert off + sz <= work, (name, off, sz, work)
        tag = f'pc:{name}'
        reg[tag] = (off, sz)
        if keep:
            persistent.add(tag)

    # Check per-pass disjointness AND live-interval disjointness along c2_order.
    # Note: corrected_flow and pc:cellstat each have two separate live spans (..c2_feat, then c2_vb/c2_cf..c2_out)
    # split by pc_l1..pc_l5 which temporarily uses h1 at [0..3,110,400).
    spans = {}
    for pos, si in enumerate(order):
        s = steps[si]
        sname = s['name']
        touched = list(dict.fromkeys([*s['inputs'], *s['outputs'], *C2_USES.get(sname, ())]))
        if s['kind'] == 'warp_prepare':
            touched = [t for t in touched if t in reg]
        else:
            ByOff = sorted(touched, key=lambda t: reg[t][0])
            for a, b in zip(ByOff, ByOff[1:]):
                oa, sa = reg[a]
                ob, _ = reg[b]
                assert oa + sa <= ob, ('c2 step overlap', sname, a, (oa, oa + sa), b, ob)
        for t in touched:
            post_net = sname in ('c2_vb', 'c2_cf', 'c2_out') and t in ('corrected_flow', 'pc:cellstat')
            key = (t, 1 if post_net else 0)
            lo, hi = spans.get(key, (pos, pos))
            spans[key] = (min(lo, pos), max(hi, pos))

    for p in persistent:
        spans[(p, 0)] = (0, len(order))

    items = list(spans.items())
    for idx_a, ((na, _), (la, ha)) in enumerate(items):
        oa, sa = reg[na]
        for (nb, _), (lb, hb) in items[idx_a + 1:]:
            if na == nb:
                continue
            if la <= hb and lb <= ha:
                ob, sb = reg[nb]
                assert oa + sa <= ob or ob + sb <= oa, ('c2 live overlap', na, (oa, oa + sa), nb, (ob, ob + sb))


# ------------------------------------------------------------------------------------------------------- IR helpers
def _setup(k):
    k.decls = PC.DECLS


def _cdesc(k, s, name):
    j = [n for n, _, _, _ in C2_VBUF_SPEC].index(name)
    return k.desc(s['ctable'] + 16 * j)


def _pdesc(k, s, name):
    return PC._vdesc(k, s, name)


def _ldu(k, d, byte):
    return k.v(f'call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> {d},i32 {byte},i32 0,i32 0)')


def _stu(k, d, byte, val):
    k.e(f'  call void @llvm.amdgcn.raw.buffer.store.i32(i32 {val},<4 x i32> {d},i32 {byte},i32 0,i32 0)')


def _ld2u(k, d, byte):
    v = k.v(f'call <2 x i32> @llvm.amdgcn.raw.buffer.load.v2i32(<4 x i32> {d},i32 {byte},i32 0,i32 0)')
    return k.v(f'extractelement <2 x i32> {v},i32 0'), k.v(f'extractelement <2 x i32> {v},i32 1')


def _st2u(k, d, byte, w0, w1):
    p0 = k.v(f'insertelement <2 x i32> poison,i32 {w0},i32 0')
    p1 = k.v(f'insertelement <2 x i32> {p0},i32 {w1},i32 1')
    k.e(f'  call void @llvm.amdgcn.raw.buffer.store.v2i32(<2 x i32> {p1},<4 x i32> {d},i32 {byte},i32 0,i32 0)')


def _ld2f(k, d, byte):
    w0, w1 = _ld2u(k, d, byte)
    return k.cast('bitcast', w0, 'i32', 'float'), k.cast('bitcast', w1, 'i32', 'float')


def _st2f(k, d, byte, v0, v1):
    _st2u(k, d, byte, k.cast('bitcast', v0, 'float', 'i32'), k.cast('bitcast', v1, 'float', 'i32'))


def _ld4f(k, d, byte):
    a0, a1 = _ld2f(k, d, byte)
    b0, b1 = _ld2f(k, d, k.op('add', byte, 8))
    return [a0, a1, b0, b1]


# lowbit (graph.LOWBIT): corrected_flow is FP16 (8 B per texel); these take the texel index and read / write it through
# IR.read / store_vector. The FP32 path keeps its original instruction order.
def _cf_half(k):
    return k.buffers['corrected_flow'].itemsize == 2


def _cf_ld(k, t, chans=range(4)):
    return [k.read('corrected_flow', k.op('add', k.op('shl', t, 2), c)) for c in chans]


def _st4f(k, d, byte, vals):
    vec = k.vec(vals)
    k.e(f'  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> {vec},<4 x i32> {d},i32 {byte},i32 0,i32 0)')


def _cold_flag(k, s):
    pf = k.desc(s['ptable'])
    return k.compare('ne', k.v(f'extractelement <4 x i32> {pf},i32 0'), 0)


def _warm_gate(k, s):
    """Quarter-grid init gated on reset == 0 and pf[0] == 0 (warm)."""
    k.gx, k.gy = (QN + 63) // 64, 1
    i = k.op('add', k.op('shl', '%gx', 6), '%tid')
    good = k.compare('ult', i, QN)
    rst = k.compare('oeq', k.read('reset_flag', 0), f(0), 'float')
    warm = k.op('xor', _cold_flag(k, s), 'true', 'i1')
    good = k.op('and', good, k.op('and', rst, warm, 'i1'), 'i1')
    k.e(f'  br i1 {good},label %work,label %exit')
    k.e('work:')
    return i, k.op('urem', i, QW), k.op('udiv', i, QW)


def _qfp_ld_b(k, s, idx):
    b4 = k.op('shl', idx, 2)
    return PC._ldf(k, _cdesc(k, s, 'qfp_bx'), b4), PC._ldf(k, _cdesc(k, s, 'qfp_by'), b4)


def _qfp_ld4(k, s, idx):
    q0, q1 = _ld2f(k, _cdesc(k, s, 'qfp_a'), k.op('shl', idx, 3))
    q2, q3 = _qfp_ld_b(k, s, idx)
    return [q0, q1, q2, q3]


def _bilerp_coords(k, mx, my):
    cx = k.clampf(mx, 0, QW - 1)
    cy = k.clampf(my, 0, QH - 1)
    fx_fl, fy_fl = k.fn('floor', cx), k.fn('floor', cy)
    fx, fy = k.fs(cx, fx_fl), k.fs(cy, fy_fl)
    x0 = k.clip(k.cast('fptosi', fx_fl, 'float', 'i32'), 0, QW - 1)
    y0 = k.clip(k.cast('fptosi', fy_fl, 'float', 'i32'), 0, QH - 1)
    x1 = k.clip(k.op('add', x0, 1), 0, QW - 1)
    y1 = k.clip(k.op('add', y0, 1), 0, QH - 1)
    taps = [k.op('add', k.op('mul', yy, QW), xx) for yy, xx in ((y0, x0), (y0, x1), (y1, x0), (y1, x1))]
    return taps, fx, fy


def _bilerp_vec(k, vals4, fx, fy):
    out = []
    for c in range(len(vals4[0])):
        top = k.lerp(vals4[0][c], vals4[1][c], fx)
        bot = k.lerp(vals4[2][c], vals4[3][c], fx)
        out.append(k.lerp(top, bot, fy))
    return out


def _anchor_later(k, cx, cy, tap_b, tap_all):
    """strict.anchor_later: 3 fixed-point steps m = c - bilinear(f, m)[2:4], then 4 * (s[0:2] - s[2:4])."""
    mx, my = cx, cy
    for _ in range(3):
        taps, fx, fy = _bilerp_coords(k, mx, my)
        s2, s3 = _bilerp_vec(k, [tap_b(t) for t in taps], fx, fy)
        mx, my = k.fs(cx, s2), k.fs(cy, s3)
    taps, fx, fy = _bilerp_coords(k, mx, my)
    s0, s1, s2, s3 = _bilerp_vec(k, [tap_all(t) for t in taps], fx, fy)
    return k.fm(k.fs(s0, s2), f(4)), k.fm(k.fs(s1, s3), f(4))


def _anchor_cf(k, cx, cy):
    if _cf_half(k):
        return _anchor_later(k, cx, cy, lambda t: _cf_ld(k, t, (2, 3)), lambda t: _cf_ld(k, t))
    cf = k.vd('corrected_flow')
    return _anchor_later(k, cx, cy,
                         lambda t: _ld2f(k, cf, k.op('add', k.op('shl', t, 4), 8)),
                         lambda t: _ld4f(k, cf, k.op('shl', t, 4)))


def _anchor_qfp(k, s, cx, cy):
    return _anchor_later(k, cx, cy,
                         lambda t: _qfp_ld_b(k, s, t),
                         lambda t: _qfp_ld4(k, s, t))


def _vec_d(k, vx, vy):
    """Quarter-cell displacement v / 4, zeroed if |v| >= VMAX (core._splat)."""
    ok = k.op('and', k.compare('olt', k.fn('fabs', vx), f(VMAX), 'float'),
              k.compare('olt', k.fn('fabs', vy), f(VMAX), 'float'), 'i1')
    return k.sel(ok, k.fm(vx, f(.25)), f(0)), k.sel(ok, k.fm(vy, f(.25)), f(0))


def _splat_2x2(k, kd, x, y, dx, dy, key, tag_prefix):
    mx = k.fa(k.cf(x), k.fm(dx, f(.5)))
    my = k.fa(k.cf(y), k.fm(dy, f(.5)))
    fx = k.cast('fptosi', k.fn('floor', k.clampf(mx, -8, QW + 8)), 'float', 'i32')
    fy = k.cast('fptosi', k.fn('floor', k.clampf(my, -8, QH + 8)), 'float', 'i32')
    for oy in (0, 1):
        for ox in (0, 1):
            tx, ty = k.op('add', fx, ox), k.op('add', fy, oy)
            inside = k.op('and', k.compare('ult', tx, QW), k.compare('ult', ty, QH), 'i1')
            tag = f'{tag_prefix}{oy}{ox}'
            k.e(f'  br i1 {inside},label %{tag},label %after_{tag}')
            k.e(f'{tag}:')
            dst = k.op('add', k.op('mul', ty, QW), tx)
            k.v(f'call i32 @llvm.amdgcn.raw.buffer.atomic.umax.i32(i32 {key},<4 x i32> {kd},'
                f'i32 {k.op("shl", dst, 2)},i32 0,i32 0)')
            k.e(f'  br label %after_{tag}')
            k.e(f'after_{tag}:')


def _resolve_key(k, kd, i, x, y, tag):
    key = _ldu(k, kd, k.op('shl', i, 2))
    hole = k.compare('eq', key, 0)
    k.e(f'  br i1 {hole},label %{tag}_fill,label %{tag}_have')
    k.e(f'{tag}_fill:')
    k.e(f'  br label %{tag}_rloop')
    k.e(f'{tag}_rloop:')
    rit = f'%{tag}_ri'
    best = f'%{tag}_rb'
    k.e(f'  {rit} = phi i32 [1,%{tag}_fill],[%{tag}_rnext,%{tag}_rloop]')
    phi_pos = len(k.code)
    k.e(f'  {best} = phi i32 [-1,%{tag}_fill],[%{tag}_rnew,%{tag}_rloop]')
    cur = best
    for sy in (-1, 0, 1):
        for sx in (-1, 0, 1):
            if sx == 0 and sy == 0:
                continue
            xx = x if sx == 0 else k.op('add' if sx > 0 else 'sub', x, rit)
            yy = y if sy == 0 else k.op('add' if sy > 0 else 'sub', y, rit)
            inside = k.op('and', k.compare('ult', xx, QW), k.compare('ult', yy, QH), 'i1')
            p = k.op('add', k.op('mul', k.clip(yy, 0, QH - 1), QW), k.clip(xx, 0, QW - 1))
            n = _ldu(k, kd, k.op('shl', p, 2))
            n = k.sel(k.op('and', inside, k.compare('ne', n, 0), 'i1'), n, '-1', 'i32')
            cur = k.v(f'call i32 @llvm.umin.i32(i32 {cur},i32 {n})')
    k.code[phi_pos] = k.code[phi_pos].replace(f'%{tag}_rnew', cur)
    k.e(f'  %{tag}_rnext = add i32 {rit},1')
    rmore = k.compare('ule', f'%{tag}_rnext', RINGS)
    k.e(f'  br i1 {rmore},label %{tag}_rloop,label %{tag}_rdone')
    k.e(f'{tag}_rdone:')
    fkey = k.sel(k.compare('ne', cur, '-1'), cur, i, 'i32')
    k.e(f'  br label %{tag}_join')
    k.e(f'{tag}_have:')
    k.e(f'  br label %{tag}_join')
    k.e(f'{tag}_join:')
    wkey = k.v(f'phi i32 [{fkey},%{tag}_rdone],[{key},%{tag}_have]')
    hbit = k.v(f'phi i32 [-2147483648,%{tag}_rdone],[0,%{tag}_have]')
    src = k.v(f'call i32 @llvm.umin.i32(i32 {k.op("and", wkey, (1 << KEY_SHIFT) - 1)},i32 {QN - 1})')
    return src, k.op('or', src, hbit)


def _c2_q8(k, c):
    return k.fm(k.fn('floor', k.fa(k.fm(k.clampf(c, 0, 1), f(255)), f(.5))), f(1 / 255))


def _c2_rgb_bil(k, name, X, Y):
    t = k.desc(TEXTURES[name], 8)
    u = k.fa(k.fm(X, f(1 / FW)), f(.5 / FW))
    v = k.fa(k.fm(Y, f(1 / FH)), f(.5 / FH))
    c = PC._img_sample(k, t, u, v, 7)
    return [_c2_q8(k, k.channel(c, j)) for j in range(3)]


def _c2_rgb_uv(k, name, u, v):
    c = PC._img_sample(k, k.desc(TEXTURES[name], 8), u, v, 7)
    return [_c2_q8(k, k.channel(c, j)) for j in range(3)]


def _c2_rgb_at(k, name, px, py):
    c = PC._img_load(k, k.desc(TEXTURES[name], 8), px, py, 7)
    return [_c2_q8(k, k.channel(c, j)) for j in range(3)]


def _vb_at_pix(k, vbd, px, py):
    cell = k.op('add', k.op('mul', k.op('lshr', py, 2), QW), k.op('lshr', px, 2))
    return _ld2f(k, vbd, k.op('shl', cell, 3))


def _c2_geometry(k, s, px, py, X, Y, vbc):
    """C2 sample positions: vB is nearest x4 of vb_q (cellstat), vA is bilinear x4 of vprev."""
    vbd = _pdesc(k, s, 'cellstat')
    va = PC.va_pixel(k, s, px, py, None)
    vx, vy = vbc
    q1x, q1y = k.fs(X, k.fm(vx, f(.5))), k.fs(Y, k.fm(vy, f(.5)))
    n1x, n1y = PC._near(k, q1x, FW), PC._near(k, q1y, FH)
    v1x, v1y = _vb_at_pix(k, vbd, n1x, n1y)
    q2x, q2y = k.fs(X, k.fm(v1x, f(.5))), k.fs(Y, k.fm(v1y, f(.5)))
    n2x, n2y = PC._near(k, q2x, FW), PC._near(k, q2y, FH)
    v2x, v2y = _vb_at_pix(k, vbd, n2x, n2y)
    return dict(q1=(q1x, q1y), q2=(q2x, q2y),
                b1=(k.fa(q1x, v1x), k.fa(q1y, v1y)),
                b2=(k.fa(q2x, v2x), k.fa(q2y, v2y)),
                a1=(k.fa(X, k.fm(va[0], f(.5))), k.fa(Y, k.fm(va[1], f(.5)))))


def _c2_stream_bil(k, px, py, X, Y, g, sink):
    u0 = k.fa(k.fm(X, f(1 / FW)), f(.5 / FW))
    v0 = k.fa(k.fm(Y, f(1 / FH)), f(.5 / FH))
    cf = PC._img_sample(k, k.desc(TEXTURES['corrected'], 8), u0, v0)
    for n in PC.STREAM:
        if n == 'WB1':
            c = _c2_rgb_bil(k, 'b', *g['q1'])
        elif n == 'WB2':
            c = _c2_rgb_bil(k, 'b', *g['q2'])
        elif n == 'WAB1':
            c = _c2_rgb_bil(k, 'a', *g['b1'])
        elif n == 'WAB2':
            c = _c2_rgb_bil(k, 'a', *g['b2'])
        elif n == 'WA1':
            c = _c2_rgb_bil(k, 'a', *g['a1'])
        elif n == 'A0':
            c = _c2_rgb_at(k, 'a', px, py)
        elif n == 'B0':
            c = _c2_rgb_at(k, 'b', px, py)
        elif n in ('SA', 'SB'):
            sg = 4 if n == 'SA' else -4
            c = _c2_rgb_uv(k, 'a' if n == 'SA' else 'b',
                           k.fa(k.fm(k.channel(cf, 0), f(sg / FW)), u0),
                           k.fa(k.fm(k.channel(cf, 1), f(sg / FH)), v0))
        else:
            c = _c2_rgb_uv(k, 'a',
                           k.fa(k.fm(k.channel(cf, 2), f(-4 / FW)), u0),
                           k.fa(k.fm(k.channel(cf, 3), f(-4 / FH)), v0))
        sink(n, c)


def _cubic_keys75(k, t):
    """Keys cubic convolution weights with a = -0.75 (PyTorch grid_sample bicubic)."""
    w0 = k.fm(k.fs(k.fm(k.fa(k.fm(t, f(-0.75)), f(1.5)), t), f(0.75)), t)
    t2 = k.fm(t, t)
    w1 = k.fa(k.fm(k.fs(k.fm(t, f(1.25)), f(2.25)), t2), f(1.0))
    w2 = k.fm(k.fa(k.fm(k.fa(k.fm(t, f(-1.25)), f(1.5)), t), f(0.75)), t)
    w3 = k.fm(k.fs(k.fm(t, f(0.75)), f(0.75)), t2)
    return w0, w1, w2, w3


def _cubic_keys75_one(k, t, dy):
    """Single Keys a = -0.75 weight w[dy] for dy in 0..3 (avoids holding all 4 wy weights live across the row loop)."""
    w0 = k.fm(k.fs(k.fm(k.fa(k.fm(t, f(-0.75)), f(1.5)), t), f(0.75)), t)
    t2 = k.fm(t, t)
    w1 = k.fa(k.fm(k.fs(k.fm(t, f(1.25)), f(2.25)), t2), f(1.0))
    w2 = k.fm(k.fa(k.fm(k.fa(k.fm(t, f(-1.25)), f(1.5)), t), f(0.75)), t)
    w3 = k.fm(k.fs(k.fm(t, f(0.75)), f(0.75)), t2)
    res = k.sel(k.compare('eq', dy, 0), w0, w1)
    res = k.sel(k.compare('eq', dy, 2), w2, res)
    return k.sel(k.compare('eq', dy, 3), w3, res)


def _bicubic_accum(k, tag, tex_name, items, acc_init):
    """Loop over warped candidates of one texture (T# 'a' or 'b'), sampling 16-tap Keys bicubic + q8."""
    td = k.desc(TEXTURES[tex_name], 8)

    def step(it, acc):
        sx, sy, wk = items[0]
        for idx in range(1, len(items)):
            eq = k.compare('eq', it, idx)
            sx = k.sel(eq, items[idx][0], sx)
            sy = k.sel(eq, items[idx][1], sy)
            wk = k.sel(eq, items[idx][2], wk)
        # Unclamped continuous floor(X), then border-clamp each integer tap index (matches torch grid_sample border).
        xc = k.clampf(sx, -8, FW + 8)
        yc = k.clampf(sy, -8, FH + 8)
        fx_fl, fy_fl = k.fn('floor', xc), k.fn('floor', yc)
        ix = k.cast('fptosi', fx_fl, 'float', 'i32')
        iy = k.cast('fptosi', fy_fl, 'float', 'i32')
        tx, ty = k.fs(xc, fx_fl), k.fs(yc, fy_fl)

        def tap_step(tp, sums):
            dx = k.op('sub', k.op('and', tp, 3), 1)
            dy = k.op('lshr', tp, 2)
            xx = k.clip(k.op('add', ix, dx), 0, FW - 1)
            yy = k.clip(k.op('add', iy, k.op('sub', dy, 1)), 0, FH - 1)
            wxd = _cubic_keys75_one(k, tx, k.op('and', tp, 3))
            wyd = _cubic_keys75_one(k, ty, dy)
            wt = k.fm(wxd, wyd)
            tex = PC._img_load(k, td, xx, yy, 7)
            return [k.fa(sums[c], k.fm(wt, k.channel(tex, c))) for c in range(3)]

        sums = PC._loop(k, f'{tag}_t', 16, [f(0), f(0), f(0)], tap_step)
        rgb = [_c2_q8(k, sums[c]) for c in range(3)]
        return [k.fa(acc[c], k.fm(wk, rgb[c])) for c in range(3)]

    k.e(f'  br label %{tag}_pre')
    k.e(f'{tag}_pre:')
    k.e(f'  br label %{tag}')
    k.e(f'{tag}:')
    it = f'%{tag}_i'
    k.e(f'  {it} = phi i32 [0,%{tag}_pre],[%{tag}_next,%{tag}_latch]')
    acc = [f'%{tag}_a{j}' for j in range(len(acc_init))]
    phi_idx = []
    for j, (name, value) in enumerate(zip(acc, acc_init)):
        phi_idx.append(len(k.code))
        k.e(f'  {name} = phi float [{value},%{tag}_pre],[%{tag}_b{j},%{tag}_latch]')
    new = step(it, acc)
    k.e(f'  br label %{tag}_latch')
    k.e(f'{tag}_latch:')
    for j, idx in enumerate(phi_idx):
        k.code[idx] = k.code[idx].replace(f'%{tag}_b{j}', new[j])
    k.e(f'  %{tag}_next = add i32 {it},1')
    more = k.compare('ult', f'%{tag}_next', len(items))
    k.e(f'  br i1 {more},label %{tag},label %{tag}_done')
    k.e(f'{tag}_done:')
    return new


# ------------------------------------------------------------------------------------------------------- 9 C2 passes
def c2_tp_cost(k, s):
    _setup(k)
    i, x, y = _warm_gate(k, s)
    qp0, qp1, qp2, qp3 = _qfp_ld4(k, s, i)
    mvx, mvy = k.fs(qp2, qp0), k.fs(qp3, qp1)
    tx = PC._near(k, k.fs(k.cf(x), mvx), QW)
    ty = PC._near(k, k.fs(k.cf(y), mvy), QH)
    ti = k.op('add', k.op('mul', ty, QW), tx)
    qt = _qfp_ld4(k, s, ti)
    _st4f(k, _cdesc(k, s, 'tp_qt'), k.op('shl', i, 4), qt)

    q = _cf_ld(k, i) if _cf_half(k) else _ld4f(k, k.vd('corrected_flow'), k.op('shl', i, 4))

    def pix_cost(fv):
        wa = q_sample(k, 'a4', x, y, fv[0], fv[1], 7)
        wb = q_sample(k, 'b4', x, y, fv[2], fv[3], 7)
        return PC._mad3(k, [k.channel(wa, c) for c in range(3)], [k.channel(wb, c) for c in range(3)])

    _st2f(k, _cdesc(k, s, 'tp_pix'), k.op('shl', i, 3), pix_cost(q), pix_cost(qt))


def c2_tp_pick(k, s):
    _setup(k)
    k.lds = True
    k.lds_floats = 672
    k.gx, k.gy = (QW + 7) // 8, (QH + 7) // 8
    rst = k.compare('oeq', k.read('reset_flag', 0), f(0), 'float')
    warm = k.op('xor', _cold_flag(k, s), 'true', 'i1')
    good = k.op('and', rst, warm, 'i1')
    k.e(f'  br i1 {good},label %work,label %exit')
    k.e('work:')
    bx = k.op('shl', '%gx', 3)
    by = k.op('shl', '%gy', 3)
    dpix = _cdesc(k, s, 'tp_pix')

    def chunks(count, tag, body):
        nch = (count + 63) // 64
        for ch in range(nch):
            ii = k.op('add', '%tid', 64 * ch)
            last = ch == nch - 1 and count % 64
            if last:
                k.e(f'  br i1 {k.compare("ult", ii, count)},label %{tag},label %after_{tag}')
                k.e(f'{tag}:')
            body(ii)
            if last:
                k.e(f'  br label %after_{tag}')
                k.e(f'after_{tag}:')
        k.barrier()

    # 14x14 halo of (p0, pt) -> LDS [0..196), [196..392)
    def load_halo(ii):
        rx = k.op('add', bx, k.op('sub', k.op('urem', ii, 14), 3))
        ry = k.op('add', by, k.op('sub', k.op('udiv', ii, 14), 3))
        valid = k.op('and', k.compare('ult', rx, QW), k.compare('ult', ry, QH), 'i1')
        p = k.index(0, k.clip(rx, 0, QW - 1), k.clip(ry, 0, QH - 1), QW, QH)
        p0, pt = _ld2f(k, dpix, k.op('shl', p, 3))
        k.lds_store(ii, k.sel(valid, p0, f(0)))
        k.lds_store(k.op('add', ii, 196), k.sel(valid, pt, f(0)))

    chunks(196, 'tp_halo', load_halo)

    # 14 rows x 10 cols horizontal box5 sums -> LDS [392..532), [532..672)
    def row_box5(ii):
        r, c = k.op('udiv', ii, 10), k.op('urem', ii, 10)
        base = k.op('add', k.op('mul', r, 14), c)
        for ch, dst0 in ((0, 392), (196, 532)):
            v = f(0)
            for dx in range(5):
                v = k.fa(v, k.lds_load(k.op('add', base, ch + dx)))
            k.lds_store(k.op('add', ii, dst0), v)

    chunks(140, 'tp_rows', row_box5)

    # 10x10 vertical box5 means + (ct < 0.8 * c0) -> LDS [0..100)
    def col_win(ii):
        r, c = k.op('udiv', ii, 10), k.op('urem', ii, 10)
        cx = k.op('add', bx, k.op('sub', c, 1))
        cy = k.op('add', by, k.op('sub', r, 1))
        in_f = k.op('and', k.compare('ult', cx, QW), k.compare('ult', cy, QH), 'i1')
        base = k.op('add', k.op('mul', r, 10), c)
        s0, st = f(0), f(0)
        for dy in range(5):
            s0 = k.fa(s0, k.lds_load(k.op('add', base, 392 + 10 * dy)))
            st = k.fa(st, k.lds_load(k.op('add', base, 532 + 10 * dy)))
        ccx, ccy = k.clip(cx, 0, QW - 1), k.clip(cy, 0, QH - 1)
        nx = k.op('add', 1, k.op('add', k.clip(ccx, 0, 2), k.clip(k.op('sub', QW - 1, ccx), 0, 2)))
        ny = k.op('add', 1, k.op('add', k.clip(ccy, 0, 2), k.clip(k.op('sub', QH - 1, ccy), 0, 2)))
        inv = k.fn('amdgcn.rcp', k.cf(k.op('mul', nx, ny)))
        c0, ct = k.fm(s0, inv), k.fm(st, inv)
        win = k.op('and', in_f, k.compare('olt', ct, k.fm(c0, f(0.8)), 'float'), 'i1')
        k.lds_store(ii, k.sel(win, f(1), f(0)))

    chunks(100, 'tp_win', col_win)

    lx, ly = k.op('and', '%tid', 7), k.op('lshr', '%tid', 3)
    x, y = k.op('add', bx, lx), k.op('add', by, ly)
    in_out = k.op('and', k.compare('ult', x, QW), k.compare('ult', y, QH), 'i1')
    k.e(f'  br i1 {in_out},label %tp_out,label %exit')
    k.e('tp_out:')
    base = k.op('add', k.op('mul', ly, 10), lx)
    cnt = f(0)
    for dy in range(3):
        for dx in range(3):
            cnt = k.fa(cnt, k.lds_load(k.op('add', base, 10 * dy + dx)))
    pick = k.compare('ogt', cnt, f(4.5), 'float')
    k.e(f'  br i1 {pick},label %tp_write,label %exit')
    k.e('tp_write:')
    pos = k.index(0, x, y, QW, QH)
    b16 = k.op('shl', pos, 4)
    if _cf_half(k):
        k.store_vector('corrected_flow', pos, _ld4f(k, _cdesc(k, s, 'tp_qt'), b16))
    else:
        _st4f(k, k.vd('corrected_flow'), b16, _ld4f(k, _cdesc(k, s, 'tp_qt'), b16))


def c2_anchor(k, s):
    _setup(k)
    i, x, y = PC._reset_gate(k, QW, QH)
    cx, cy = k.cf(x), k.cf(y)
    vbx, vby = _anchor_cf(k, cx, cy)
    _st2f(k, _pdesc(k, s, 'cellstat'), k.op('shl', i, 3), vbx, vby)

    cold = _cold_flag(k, s)
    k.e(f'  br i1 {cold},label %va_cold,label %va_warm')
    k.e('va_cold:')
    k.e('  br label %va_join')
    k.e('va_warm:')
    wax, way = _anchor_qfp(k, s, cx, cy)
    k.e('  br label %va_join')
    k.e('va_join:')
    vax = k.v(f'phi float [{vbx},%va_cold],[{wax},%va_warm]')
    vay = k.v(f'phi float [{vby},%va_cold],[{way},%va_warm]')
    dv = _pdesc(k, s, 'vprev')
    b4 = k.op('shl', i, 2)
    PC._sth(k, dv, b4, vax)
    PC._sth(k, dv, k.op('add', b4, 2), vay)
    _stu(k, _cdesc(k, s, 'key_b'), b4, 0)
    _stu(k, _cdesc(k, s, 'key_a'), b4, 0)


def c2_splat(k, s):
    _setup(k)
    i, x, y = PC._reset_gate(k, QW, QH)
    qf = _cf_ld(k, i) if _cf_half(k) else _ld4f(k, k.vd('corrected_flow'), k.op('shl', i, 4))
    _st2f(k, _cdesc(k, s, 'qfp_a'), k.op('shl', i, 3), qf[0], qf[1])
    b4 = k.op('shl', i, 2)
    PC._stf(k, _cdesc(k, s, 'qfp_bx'), b4, qf[2])
    PC._stf(k, _cdesc(k, s, 'qfp_by'), b4, qf[3])

    # Flat depth z = 0.5 -> zq = 8191, (zq + 1) << 18 = 0x80000000u (-2147483648).
    key = k.op('or', i, -2147483648)
    vbx, vby = _ld2f(k, _pdesc(k, s, 'cellstat'), k.op('shl', i, 3))
    dxb, dyb = _vec_d(k, vbx, vby)
    _splat_2x2(k, _cdesc(k, s, 'key_b'), x, y, dxb, dyb, key, 'spb')

    vax, vay = PC._vprev(k, s, i, None)
    dxa, dya = _vec_d(k, k.fs(f(0), vax), k.fs(f(0), vay))
    _splat_2x2(k, _cdesc(k, s, 'key_a'), x, y, dxa, dya, key, 'spa')


def c2_resolve(k, s):
    _setup(k)
    i, x, y = PC._reset_gate(k, QW, QH)
    src_b, wb = _resolve_key(k, _cdesc(k, s, 'key_b'), i, x, y, 'rb')
    src_a, wa = _resolve_key(k, _cdesc(k, s, 'key_a'), i, x, y, 'ra')
    _st2u(k, _pdesc(k, s, 'nbr'), k.op('shl', i, 3), wb, wa)

    vbx, vby = _ld2f(k, _pdesc(k, s, 'cellstat'), k.op('shl', src_b, 3))
    dxb, dyb = _vec_d(k, vbx, vby)
    vax, vay = PC._vprev(k, s, src_a, None)
    dxa, dya = _vec_d(k, k.fs(f(0), vax), k.fs(f(0), vay))
    if _cf_half(k):
        k.store_vector('corrected_flow', i, [k.fm(dxb, f(.5)), k.fm(dyb, f(.5)), k.fm(dxa, f(.5)), k.fm(dya, f(.5))])
    else:
        _st4f(k, k.vd('corrected_flow'), k.op('shl', i, 4),
              [k.fm(dxb, f(.5)), k.fm(dyb, f(.5)), k.fm(dxa, f(.5)), k.fm(dya, f(.5))])


def c2_feat(k, s):
    W = c2_weights()
    _setup(k)
    px0, py, i = PC._tile(k, s, swz=True)
    Y = k.cf(py)
    vbd = _pdesc(k, s, 'cellstat')
    sba = _pdesc(k, s, 'nbr')
    D = ('WB2', 'WAB1', 'WAB2', 'WA1', 'A0', 'B0', 'SA', 'SB', 'SAA')
    P = {'WAB2': ('WB2', 0), 'WA1': ('WAB1', 1), 'B0': ('A0', 2), 'SB': ('SA', 3), 'SAA': ('SB', 4)}

    def body_c(it, a):
        ix = k.op('add', k.op('and', py, 1), k.op('shl', it, 1))
        px = k.op('add', px0, ix)
        X = k.cf(px)
        vbc = _ld2f(k, vbd, k.op('shl', i, 3))
        g = _c2_geometry(k, s, px, py, X, Y, vbc)
        k.blocks = getattr(k, 'blocks', 0) + 1
        nb = k.blocks
        k.e(f'  br label %c2st{nb}')
        k.e(f'c2st{nb}:')
        out = list(a)
        held = {}

        def sink(n, c):
            if n == 'WB1':
                held['WB1'] = c
                for j in range(3):
                    out[j] = k.fa(a[j], c[j])
                return
            j = D.index(n)
            out[3 + j] = k.fa(a[3 + j], PC._mad3(k, c, held['WB1']))
            if n in P:
                o, pj = P[n]
                out[12 + pj] = k.fa(a[12 + pj], PC._mad3(k, held.pop(o), c))
            if n in ('WB2', 'WAB1', 'A0', 'SA', 'SB'):
                held[n] = c
        _c2_stream_bil(k, px, py, X, Y, g, sink)
        return out

    NS = 19
    k.lds = True
    k.lds_floats = 32 * NS
    sums17 = k.accumulate('pxc', 2, [f(0)] * 17, body_c)

    lead = k.compare('eq', k.op('and', '%tid', 24), 0)
    slot = k.op('or', k.op('and', '%tid', 7), k.op('shl', k.op('lshr', '%tid', 5), 3))
    base = k.op('add', slot, k.op('mul', k.v(f'call i32 @llvm.umin.i32(i32 {k.op("and", "%tid", 24)},i32 1)'), 16 * NS))
    for j, v in enumerate(PC._swz_reduce(k, sums17, ['add'] * 17)):
        k.lds_store(k.op('add', base, 16 * j), v)

    # Hole bits (bit 0 = hole_b, bit 1 = hole_a) on the 3x2 neighborhood around this pixel row, after pxc frees VGPRs.
    cx, cy = k.op('lshr', px0, 2), k.op('lshr', py, 2)
    iy = k.op('and', py, 3)
    ty_ = k.fa(k.fm(k.cf(iy), f(.25)), f(.625))
    oy = k.op('sub', k.cast('fptosi', k.fn('floor', ty_), 'float', 'i32'), 1)
    fy = k.fs(ty_, k.fn('floor', ty_))
    hbits = '0'
    for dy in (0, 1):
        for dx in (-1, 0, 1):
            n = PC._cell(k, cx, k.op('add', cy, oy), dx, dy)
            w0, w1 = _ld2u(k, sba, k.op('shl', n, 3))
            wi = k.op('or', k.op('lshr', w0, 31), k.op('shl', k.op('lshr', w1, 31), 1))
            hbits = k.op('or', hbits, k.op('shl', wi, 2 * (3 * dy + dx + 1)))

    def hole_up(ix, bit):
        tx = k.fa(k.fm(k.cf(ix), f(.25)), f(.625))
        c0 = k.cast('fptosi', k.fn('floor', tx), 'float', 'i32')
        fx = k.fs(tx, k.cf(c0))

        def h(dx, dy):
            sh = k.op('add', k.op('shl', k.op('add', k.op('add', k.op('mul', dy, 3), c0), dx), 1), bit)
            return k.cf(k.op('and', k.op('lshr', hbits, sh), 1))
        return PC._q8h(k, k.lerp(k.lerp(h(0, 0), h(1, 0), fx), k.lerp(h(0, 1), h(1, 1), fx), fy))

    ix0 = k.op('and', py, 1)
    ix1 = k.op('add', ix0, 2)
    hs0 = k.fa(hole_up(ix0, 0), hole_up(ix1, 0))
    hs1 = k.fa(hole_up(ix0, 1), hole_up(ix1, 1))
    for j, v in enumerate(PC._swz_reduce(k, [hs0, hs1], ['add', 'add'])):
        k.lds_store(k.op('add', base, 16 * (17 + j)), v)

    k.e(f'  br i1 {lead},label %red_lead,label %exit')
    k.e('red_lead:')
    S = [k.lds_load(k.op('add', slot, 16 * j)) for j in range(NS)]

    w0, b0 = W['l0.weight'], W['l0.bias']
    acc = [PC.lit(b0[o]) for o in range(PC.NC)]
    DUP = {11: 9, 12: 10, 18: 17, 21: 20}

    def fold(j, v):
        if j in DUP:
            return
        for o in range(PC.NC):
            w = float(w0[o][j][0][0]) + sum(float(w0[o][d][0][0]) for d, t in DUP.items() if t == j)
            acc[o] = k.fa(acc[o], k.fm(v, PC.lit(w)))

    q8m = lambda v: k.fm(v, f(1 / 8))   # noqa: E731
    q4m = lambda v: k.fm(v, f(.5))      # noqa: E731
    for j in range(3):
        fold(j, k.fs(q8m(S[j]), f(.5)))
    d9 = [q4m(S[3 + j]) for j in range(9)]
    for j, v in enumerate(d9[:8] + [d9[6], d9[7], d9[8]]):
        fold(3 + j, v)
    p5 = [q4m(S[12 + j]) for j in range(5)]
    for j, v in enumerate(p5[:4] + [p5[3], p5[4]]):
        fold(14 + j, v)
    hB, hA = q8m(S[17]), q8m(S[18])
    for j, v in enumerate((hB, hB, hA)):
        fold(20 + j, v)

    vbx, vby = _ld2f(k, vbd, k.op('shl', i, 3))
    vax, vay = PC._vprev(k, s, i, None)
    nb_b, nb_a = f(0), f(0)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dx == 0 and dy == 0:
                continue
            n = PC._cell(k, cx, cy, dx, dy)
            nbx, nby = _ld2f(k, vbd, k.op('shl', n, 3))
            nb_b = PC._mx(k, nb_b, PC._norm(k, vbx, vby, nbx, nby))
            nax, nay = PC._vprev(k, s, n, None)
            nb_a = PC._mx(k, nb_a, PC._norm(k, vax, vay, nax, nay))

    cellf = [k.clampf(k.fm(vbx, f(1 / 32)), -4, 4), k.clampf(k.fm(vby, f(1 / 32)), -4, 4),
             k.clampf(k.fm(vax, f(1 / 32)), -4, 4), k.clampf(k.fm(vay, f(1 / 32)), -4, 4),
             k.clampf(k.fm(PC._norm(k, vbx, vby, vax, vay), f(1 / 16)), 0, 4),
             k.clampf(k.fm(nb_b, f(1 / 8)), 0, 4), k.clampf(k.fm(nb_a, f(1 / 8)), 0, 4)]
    for j, v in enumerate(cellf):
        fold(23 + j, v)
    # Features 30..44 (jump, zrel, sky, vq2z) are identically 0.0 under flat depth zB = zA = 0.5.
    for o in range(PC.NC):
        PC.act_st(k, s, 'h0', o, i, PC._relu(k, acc[o]))


def c2_vb(k, s):
    _setup(k)
    i, x, y = PC._reset_gate(k, QW, QH)
    vbx, vby = _anchor_qfp(k, s, k.cf(x), k.cf(y))
    _st2f(k, _pdesc(k, s, 'cellstat'), k.op('shl', i, 3), vbx, vby)


def c2_cf(k, s):
    _setup(k)
    i, _, _ = PC._reset_gate(k, QW, QH)
    wb, wa = _ld2u(k, _pdesc(k, s, 'nbr'), k.op('shl', i, 3))
    src_b = k.v(f'call i32 @llvm.umin.i32(i32 {k.op("and", wb, (1 << KEY_SHIFT) - 1)},i32 {QN - 1})')
    src_a = k.v(f'call i32 @llvm.umin.i32(i32 {k.op("and", wa, (1 << KEY_SHIFT) - 1)},i32 {QN - 1})')
    vbx, vby = _ld2f(k, _pdesc(k, s, 'cellstat'), k.op('shl', src_b, 3))
    dxb, dyb = _vec_d(k, vbx, vby)
    vax, vay = PC._vprev(k, s, src_a, None)
    dxa, dya = _vec_d(k, k.fs(f(0), vax), k.fs(f(0), vay))
    if _cf_half(k):
        k.store_vector('corrected_flow', i, [k.fm(dxb, f(.5)), k.fm(dyb, f(.5)), k.fm(dxa, f(.5)), k.fm(dya, f(.5))])
    else:
        _st4f(k, k.vd('corrected_flow'), k.op('shl', i, 4),
              [k.fm(dxb, f(.5)), k.fm(dyb, f(.5)), k.fm(dxa, f(.5)), k.fm(dya, f(.5))])


def c2_out(k, s):
    _setup(k)
    _, x, y = k.init(FW, FH)
    reset = k.read('reset_flag', 0)
    paused = k.compare('une', reset, f(0), 'float')
    k.e(f'  br i1 {paused},label %copy,label %infer')
    k.e('copy:')
    k.tstore('mid', x, y, k.tex('b', x, y))
    k.e('  br label %exit')
    k.e('infer:')
    X, Y = k.cf(x), k.cf(y)
    u = k.fm(k.fa(X, f(.5)), f(1 / FW))
    v = k.fm(k.fa(Y, f(.5)), f(1 / FH))
    L = []
    for t in range(3):
        c = PC._img_sample(k, k.desc(s['ptable'] + 32 * (t + 1), 8), u, v)
        L += [k.channel(c, j) for j in range(4)]
    pm = k.v(f'extractelement <4 x i32> {k.desc(s["ptable"])},i32 1')
    off_s = k.compare('ne', k.op('and', pm, 1), 0)
    off_a = k.compare('ne', k.op('and', pm, 2), 0)
    for j, off in ((5, off_s), (6, off_s), (4, off_a)):
        L[j] = k.sel(off, f(-1000), L[j])
    m = L[0]
    for l_ in L[1:]:
        m = PC._mx(k, m, l_)
    w = [k.fn('exp2', k.fs(l_, m)) for l_ in L]
    tot = w[0]
    for w_ in w[1:]:
        tot = k.fa(tot, w_)
    wn = {}
    for wk, n in zip(w, PC.CAND12):
        wn[n] = wk if n not in wn else k.fa(wn[n], wk)

    from emit import subfix_source_drop, subfix_dest_core, _sf_mad3, _sf_max, _sf_min
    g2_sf = k.v(f'extractelement <4 x i32> {k.desc(s["gtable"] + 128)},i32 0')
    subfix = k.compare('ne', k.op('and', g2_sf, 256), 0)
    a0 = _c2_rgb_at(k, 'a', x, y)
    b0 = _c2_rgb_at(k, 'b', x, y)
    base_acc = [k.fa(k.fm(wn['A0'], a0[j]), k.fm(wn['B0'], b0[j])) for j in range(3)]
    bic = k.compare('ne', k.op('and', pm, 4), 0)
    vbd = _pdesc(k, s, 'cellstat')
    cell = k.op('add', k.op('mul', k.op('lshr', y, 2), QW), k.op('lshr', x, 2))
    vx, vy = _ld2f(k, vbd, k.op('shl', cell, 3))
    q1x, q1y = k.fs(X, k.fm(vx, f(.5))), k.fs(Y, k.fm(vy, f(.5)))
    v1x, v1y = _vb_at_pix(k, vbd, PC._near(k, q1x, FW), PC._near(k, q1y, FH))
    q2x, q2y = k.fs(X, k.fm(v1x, f(.5))), k.fs(Y, k.fm(v1y, f(.5)))
    v2x, v2y = _vb_at_pix(k, vbd, PC._near(k, q2x, FW), PC._near(k, q2y, FH))
    b1 = (k.fa(q1x, v1x), k.fa(q1y, v1y))
    b2 = (k.fa(q2x, v2x), k.fa(q2y, v2y))
    if PC.HUDFIX:
        # HUDFIX A.2 as pc_out (pcnet._hud_drop): a warped candidate sampling the hud file gets weight 0
        cfh = PC._img_sample(k, k.desc(TEXTURES['corrected'], 8), u, v)
        vah = PC.va_pixel(k, s, x, y, None)
        pts = dict(WB1=(q1x, q1y), WB2=(q2x, q2y), WAB1=b1, WAB2=b2,
                   WA1=(k.fa(X, k.fm(vah[0], f(.5))), k.fa(Y, k.fm(vah[1], f(.5)))),
                   SA=(k.fa(X, k.fm(k.channel(cfh, 0), f(4))), k.fa(Y, k.fm(k.channel(cfh, 1), f(4)))),
                   SB=(k.fs(X, k.fm(k.channel(cfh, 0), f(4))), k.fs(Y, k.fm(k.channel(cfh, 1), f(4)))),
                   SAA=(k.fs(X, k.fm(k.channel(cfh, 2), f(4))), k.fs(Y, k.fm(k.channel(cfh, 3), f(4)))))
        tot = PC._hud_drop(k, s, pts, [n for n in PC.STREAM if n in pts], wn, tot)
    shA_c = k.clampf(k.fm(k.fs(_sf_max(k, k.fn('fabs', k.fs(b1[0], X)), k.fn('fabs', k.fs(b1[1], Y))), f(2)), f(.5)), 0, 1)
    shB_c = k.clampf(k.fm(k.fs(_sf_max(k, k.fn('fabs', k.fs(q1x, X)), k.fn('fabs', k.fs(q1y, Y))), f(2)), f(.5)), 0, 1)
    sf_mov_c = _sf_max(k, shA_c, shB_c)
    wa_sc = wn['WAB1']
    for n_a in ('WAB2', 'WA1', 'SA', 'SAA'):
        wa_sc = k.fa(wa_sc, wn[n_a])
    wb_sc = k.fa(k.fa(wn['WB1'], wn['WB2']), wn['SB'])
    two_wc = k.compare('ogt', _sf_min(k, wa_sc, wb_sc), k.fm(k.fa(wa_sc, wb_sc), f(.05)), 'float')
    sf_act_c = k.op('and', subfix, k.op('and', two_wc, k.compare('ogt', sf_mov_c, f(0), 'float'), 'i1'), 'i1')
    sf_in_c = f'hj{k.blocks}' if PC.HUDFIX else 'infer'
    k.e(f'  br i1 {sf_act_c},label %sf_c2,label %sf_c2_done')
    k.e('sf_c2:')
    ca_c = _c2_rgb_bil(k, 'a', b1[0], b1[1])
    cb_c = _c2_rgb_bil(k, 'b', q1x, q1y)
    dab_c = _sf_mad3(k, ca_c, cb_c)
    run_c2s = k.compare('ogt', dab_c, f(.025), 'float')
    k.e(f'  br i1 {run_c2s},label %sf_c2_conf,label %sf_c2_done')
    k.e('sf_c2_conf:')
    au_c = k.fm(k.fa(b1[0], f(.5)), f(1 / FW))
    av_c = k.fm(k.fa(b1[1], f(.5)), f(1 / FH))
    bu_c = k.fm(k.fa(q1x, f(.5)), f(1 / FW))
    bv_c = k.fm(k.fa(q1y, f(.5)), f(1 / FH))
    da_c, db_c, _ = subfix_source_drop(k, s, f(0), f(0), au_c, av_c, bu_c, bv_c,
                                       ca_c, cb_c, dab_c, shA_c, shB_c, f(.5), f(.5),
                                       has_hist=False, has_box4=False, has_onesided_gate=False)
    fl_wab_c = k.fm(f(.05), k.fm(db_c, k.fs(f(1), da_c)))
    fl_wb_c = k.fm(f(.05), k.fm(da_c, k.fs(f(1), db_c)))
    warped_c = [n for n in PC.STREAM if n not in ('A0', 'B0')]
    wn_c = {}
    rem_c = None
    for n_k in warped_c:
        dr_k = db_c if n_k in PC.B_SIDE else da_c
        kept_k = k.fm(wn[n_k], k.fs(f(1), dr_k))
        if n_k == 'WAB1':
            kept_k = _sf_max(k, kept_k, fl_wab_c)
        elif n_k == 'WB1':
            kept_k = _sf_max(k, kept_k, fl_wb_c)
        dk = k.fs(wn[n_k], kept_k)
        rem_c = dk if rem_c is None else k.fa(rem_c, dk)
        wn_c[n_k] = kept_k
    tot_c = k.fs(tot, rem_c)
    k.e('  br label %sf_c2_done')
    k.e('sf_c2_done:')
    for n_k in warped_c:
        wn[n_k] = k.v(f'phi float [{wn[n_k]},%{sf_in_c}],[{wn[n_k]},%sf_c2],[{wn_c[n_k]},%sf_c2_conf]')
    tot = k.v(f'phi float [{tot},%{sf_in_c}],[{tot},%sf_c2],[{tot_c},%sf_c2_conf]')
    k.e(f'  br i1 {bic},label %bic_path,label %bil_path')

    k.e('bil_path:')
    bil_acc = list(base_acc)
    for n, (sx, sy), tname in (
        ('WB1', (q1x, q1y), 'b'), ('WB2', (q2x, q2y), 'b'),
        ('WAB1', b1, 'a'), ('WAB2', b2, 'a'),
    ):
        c = _c2_rgb_bil(k, tname, sx, sy)
        bil_acc = [k.fa(bil_acc[j], k.fm(wn[n], c[j])) for j in range(3)]
    Xb, Yb = k.cf(x), k.cf(y)
    val = PC.va_pixel(k, s, x, y, None)
    cwa = _c2_rgb_bil(k, 'a', k.fa(Xb, k.fm(val[0], f(.5))), k.fa(Yb, k.fm(val[1], f(.5))))
    bil_acc = [k.fa(bil_acc[j], k.fm(wn['WA1'], cwa[j])) for j in range(3)]
    ub = k.fm(k.fa(Xb, f(.5)), f(1 / FW))
    vb = k.fm(k.fa(Yb, f(.5)), f(1 / FH))
    cfl = PC._img_sample(k, k.desc(TEXTURES['corrected'], 8), ub, vb)
    for n, tname, dx, dy in (
        ('SA', 'a', k.fm(k.channel(cfl, 0), f(4 / FW)), k.fm(k.channel(cfl, 1), f(4 / FH))),
        ('SB', 'b', k.fm(k.channel(cfl, 0), f(-4 / FW)), k.fm(k.channel(cfl, 1), f(-4 / FH))),
        ('SAA', 'a', k.fm(k.channel(cfl, 2), f(-4 / FW)), k.fm(k.channel(cfl, 3), f(-4 / FH))),
    ):
        c = _c2_rgb_uv(k, tname, k.fa(dx, ub), k.fa(dy, vb))
        bil_acc = [k.fa(bil_acc[j], k.fm(wn[n], c[j])) for j in range(3)]
    k.e('  br label %blend_join')

    k.e('bic_path:')
    Xc, Yc = k.cf(x), k.cf(y)
    uc = k.fm(k.fa(Xc, f(.5)), f(1 / FW))
    vc = k.fm(k.fa(Yc, f(.5)), f(1 / FH))
    cfc_b = PC._img_sample(k, k.desc(TEXTURES['corrected'], 8), uc, vc)
    sb_pt = (k.fs(Xc, k.fm(k.channel(cfc_b, 0), f(4))), k.fs(Yc, k.fm(k.channel(cfc_b, 1), f(4))))
    b_items = [(q1x, q1y, wn['WB1']), (q2x, q2y, wn['WB2']), (*sb_pt, wn['SB'])]
    bic_b = _bicubic_accum(k, 'bicb', 'b', b_items, base_acc)
    cfc_a = PC._img_sample(k, k.desc(TEXTURES['corrected'], 8), uc, vc)
    sa_pt = (k.fa(Xc, k.fm(k.channel(cfc_a, 0), f(4))), k.fa(Yc, k.fm(k.channel(cfc_a, 1), f(4))))
    saa_pt = (k.fs(Xc, k.fm(k.channel(cfc_a, 2), f(4))), k.fs(Yc, k.fm(k.channel(cfc_a, 3), f(4))))
    va = PC.va_pixel(k, s, x, y, None)
    a1 = (k.fa(Xc, k.fm(va[0], f(.5))), k.fa(Yc, k.fm(va[1], f(.5))))
    a_items = [(*b1, wn['WAB1']), (*b2, wn['WAB2']), (*a1, wn['WA1']), (*sa_pt, wn['SA']), (*saa_pt, wn['SAA'])]
    bic_acc = _bicubic_accum(k, 'bica', 'a', a_items, bic_b)
    k.e('  br label %blend_join')

    k.e('blend_join:')
    acc = [k.v(f'phi float [{bil_acc[j]},%bil_path],[{bic_acc[j]},%bica_done]') for j in range(3)]
    inv = k.fn('amdgcn.rcp', tot)
    # HUDFIX: kept weight under .02 of the top candidate's (the full sum is >= 1) -> B(p), as pc_out
    good = k.op('and', k.compare('ogt', tot, f(.02 if PC.HUDFIX else 0), 'float'), k.compare('olt', tot, f(INF), 'float'), 'i1')
    use_b = k.op('or', k.op('xor', good, 'true', 'i1'), PC._hud_file(k, s, x, y), 'i1')
    k.e(f'  br i1 {use_b},label %use_b_raw,label %use_blend')
    k.e('use_b_raw:')
    b_raw = _c2_rgb_at(k, 'b', x, y)
    k.e('  br label %out_store')
    k.e('use_blend:')
    blended = [k.clampf(k.fm(v_, inv), 0, 1) for v_ in acc]
    k.e('  br label %out_store')
    k.e('out_store:')
    rgb = [k.v(f'phi float [{b_raw[j]},%use_b_raw],[{blended[j]},%use_blend]') for j in range(3)]
    g2_sf2 = k.v(f'extractelement <4 x i32> {k.desc(s["gtable"] + 128)},i32 0')
    run_c2d = k.op('and', k.compare('ne', k.op('and', g2_sf2, 256), 0), k.op('xor', use_b, 'true', 'i1'), 'i1')
    k.e(f'  br i1 {run_c2d},label %sf_c2_dpre,label %sf_c2_ddone')
    k.e('sf_c2_dpre:')
    ud = k.fm(k.fa(k.cf(x), f(.5)), f(1 / FW))
    vd = k.fm(k.fa(k.cf(y), f(.5)), f(1 / FH))
    cfd = PC._img_sample(k, k.desc(TEXTURES['corrected'], 8), ud, vd)
    cf0d, cf1d = k.channel(cfd, 0), k.channel(cfd, 1)
    mov_d = k.clampf(k.fm(k.fs(k.fm(_sf_max(k, k.fn('fabs', cf0d), k.fn('fabs', cf1d)), f(4)), f(2)), f(.5)), 0, 1)
    a0d = _c2_rgb_at(k, 'a', x, y)
    b0d = _c2_rgb_at(k, 'b', x, y)
    d0d = _sf_mad3(k, a0d, b0d)
    aud = k.fa(ud, k.fm(cf0d, f(1 / QW)))
    avd = k.fa(vd, k.fm(cf1d, f(1 / QH)))
    bud = k.fs(ud, k.fm(cf0d, f(1 / QW)))
    bvd = k.fs(vd, k.fm(cf1d, f(1 / QH)))
    rgb_d, dlbl = subfix_dest_core(k, s, ud, vd, cf0d, cf1d, aud, avd, bud, bvd, rgb, d0d, b0d, mov_d, 'sf_c2_dpre', '_c2', has_box4=False, a0=a0d)
    k.e('  br label %sf_c2_ddone')
    k.e('sf_c2_ddone:')
    rgb = [k.v(f'phi float [{rgb[j]},%out_store],[{rgb_d[j]},%{dlbl}]') for j in range(3)]
    k.tstore('mid', x, y, k.vec(rgb + [f(1)]))


EMITTERS = {n: globals()[n] for n in PASSES}
