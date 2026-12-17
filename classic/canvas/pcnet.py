"""pcnet 'vq' (m2q retrained on the console's inputs, tools/pcnet_port/vq.py) on the game's vectors: mv mode, net order.

The runtime dispatches, after depth_near and gmv_clear / gmv_splat / gmv_resolve (unchanged: B's quarter splat
-> corrected_flow, gmv_stats for the CPU check), these passes instead of gmv_post / gmv_gather when the net is on
(/data/bb_probe/gmv_flags 4th field, default on), A's stored vectors are valid (previous frame was mv mode, seq + 1,
not cold) and depth A is valid (zuse). Otherwise mv mode runs the f2596069 / e19909a gather exactly as before,
plus pc_vcopy.

Torch model: E:/ngfg/work/pcnet model.Net2 (c 12, ce 16, no refine) with qfeat2 on the 'nofull' inputs, vq.py
definitions. Names: p = pixel (x, y integer, centre x), cell = (x >> 2, y >> 2), vB(p) = game vector (display px,
B -> A) x scale, NaN / +-inf -> 0, clamped +-1024 (core.to_gpu), nearest(q) = rint(clamp(q, 0, W-1)) (grid_sample
nearest + border), bilinear = the sampler (clamp to edge, align_corners False), q8(c) = floor(255 c + .5) / 255.

pc_cell    (quarter) cellstat = (pool4 vB, max4x4 lz(zB), hole of B's splat = key 0); key = 0
pc_splat   (quarter) A's cells forward along their own vector (-vAq), key = (near depth A 14 bit + 1) << 18 | s
pc_resolve (quarter) A's winner (holes: farthest key on rings 1..4, else own) -> corrected_flow.zw = .5 D, hole flag
pc_nbr     (quarter) the 3x3 cell features: nbr_dis(pool4 vB), nbr_dis(vAq), jump, vq2z: zN = local near (FP16)
pc_feat    (quarter) the 38 qfeat2 features from the 16 pixels of the cell (vq2z: + the 7 zfeat_cb depth features),
                     1x1 l0 + relu -> h0 (12, FP16)
pc_l1      (quarter) DW 3x3 + 1x1 + relu -> h1 (12, FP16)
pc_pool    (eighth)  2x2 average -> e0 (12)
pc_d1/2/3  (eighth)  d1 = DW + 1x1 12->16 + relu; e2 = e1 + DW(dil 2); e3 = e2 + DW(dil 4); u = up 1x1 16->12
pc_l5a     (quarter) g = relu(h1 + bilinear(u)) in place of h1
pc_l5      (quarter) DW + 1x1 + relu, head 1x1 -> 12 logits (3 RGBA FP16 textures)
pc_out     (full)    bilinear logits, softmax over the 12 candidates (SA, SB twice: nofull), blend -> mid
pc_vcopy   (quarter) vprev = the game's vector at (4x + 2, 4y + 2) (F1q on: at the nearest depth sample), raw FP16
                     (A's vector next frame)
Activations cross FP16 storage (planar, 2 bytes), all arithmetic FP32. Weights are FP32 literals.
Table (ptable, build.py): +0 flags {pcmode, candidate mask, sx, sy}, +32 / +64 / +96 logit T#s, +128 + 16 j V#s of
PC_BUFFERS[j]. sx / sy (F4): 0 = standard target; on a gv_wide target (canvas_live.h cv_mv_wide, the one gmv_splat_w
decodes) the FP32 bits of target size / display per axis.
gv_wide (F4): every game-vector read (_vel: pc_cell, geometry in pc_feat / pc_out, pc_vcopy -> vprev, hence also
va_pixel, pc_nbr and the A splat next frame) of a gv_wide frame maps the display pixel to the target's own texel as
gmv_splat_w does (nearest: floor((p + .5) * sx), clamped to the T# size) and decodes per axis with gwide {ax, ay, bx,
by}: v = a * raw + b (display px, B -> A), then the same clean at scale 1 (gmv_splat_w ignores the title scale; it
zeroes |v| >= 1024 where the clean clamps, as on standard targets). A uniform branch per read (flags.z is a table
constant, s_cbranch): with flags.z = 0 the old load and clean x scale run on the same values, bit for bit
(tools/pcnet_port/wide_check.py)."""
import json
import os as _os
import struct
from pathlib import Path
from emit import f, QW, QH, QN
from gmv import DECLS as GMV_DECLS, KEY_SHIFT, RINGS, VMAX
from depth import f1q_sample

FW, FH = 1920, 1080
EW, EH = QW // 2, QH // 2
EN = EW * EH
DECLS = GMV_DECLS + """declare float @llvm.rint.f32(float)
declare float @llvm.log2.f32(float)
declare <2 x i32> @llvm.amdgcn.raw.buffer.load.v2i32(<4 x i32>,i32,i32,i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.v2i32(<2 x i32>,<4 x i32>,i32,i32,i32 immarg)
"""
# A's per-pixel vector for WA1 / a1: 'vq' nearest cell (blocky: squares on the console), 'vq2' bilinear between the
# cell centres (tools/pcnet_port/vq.py VARIANT); the quarter features use the cell values in both
def va_bilinear():
    return weights().get('_meta', {}).get('variant', 'vq') == 'vq2'


def zfeat():
    """vq2z (tools/pcnet_port/vq.py zfeat_cb): + 7 depth features relative to the local near layer"""
    return bool(weights().get('_meta', {}).get('args', {}).get('zfeat'))
# candidates rounded to 8 bit as the training cache (q8) or not (saves ~6 VALU per channel; < 0.5/255 per candidate)
Q8 = False
NC = 12
WEIGHTS = Path(__file__).resolve().parent / 'pcnet_weights.json'
INF = float('inf')
LOG2E = 1.4426950408889634

# pool buffers of the net order (placed by build.place_pc): name -> (bytes, persistent)
PC_BUFFERS = (
    ('vprev', QN * 4, True),           # A's vector at the cell centres, raw FP16 x 2 (pc_vcopy -> next frame)
    ('cellstat', QN * 16, False),      # FP32 x 4: pool4 vB x, y, cell max lz(zB), holes (B + 2 A)
    ('nbr', QN * 8, False),            # FP16 x 4: nbr_dis(vB) / 8, nbr_dis(vA) / 8, jump (clamped as qfeat), zN (vq2z) or 0
    ('h0a', QN * 2 * 4, False), ('h0b', QN * 2 * 8, False),     # h0 channels 0-3 / 4-11
    ('h1', QN * 2 * 12, False),        # h1, then g in place
    ('e0', EN * 2 * 12, False), ('e1', EN * 2 * 16, False), ('e2', EN * 2 * 16, False), ('u', EN * 2 * 12, False),
    ('lg0', QN * 8, False), ('lg1', QN * 8, False), ('lg2', QN * 8, False),   # logits as RGBA16F textures
    # F1q index of B's cells, 2 bits per cell, 16 cells per dword (depth.f1q_sample: gmv_splat / gmv_splat_w write it,
    # pc_vcopy reads it instead of the 4 depth texels); last, so every other buffer keeps its V# and its place
    ('zidx', QN // 16 * 4, True),
)
# planar FP16 tensors: name -> [(buffer, first channel, channels)], cells
TENSORS = {'h0': ([('h0a', 0, 4), ('h0b', 4, 8)], QN), 'h1': ([('h1', 0, 12)], QN), 'e0': ([('e0', 0, 12)], EN),
           'e1': ([('e1', 0, 16)], EN), 'e2': ([('e2', 0, 16)], EN), 'u': ([('u', 0, 12)], EN)}
PASSES = ('pc_cell', 'pc_splat', 'pc_resolve', 'pc_nbr', 'pc_feat', 'pc_l1', 'pc_pool', 'pc_d1', 'pc_d2', 'pc_d3', 'pc_l5a',
          'pc_l5', 'pc_out', 'pc_vcopy')
# per pass: pool buffers read / written (build.place_pc checks the lifetimes with these)
USES = {'pc_cell': ('cellstat', 'gmv_key'), 'pc_splat': ('vprev', 'gmv_key'),
        'pc_resolve': ('vprev', 'gmv_key', 'cellstat', 'corrected_flow'),
        'pc_nbr': ('vprev', 'cellstat', 'nbr'), 'pc_feat': ('vprev', 'cellstat', 'nbr', 'corrected_flow', 'h0a', 'h0b'), 'pc_l1': ('h0a', 'h0b', 'h1'),
        'pc_pool': ('h1', 'e0'), 'pc_d1': ('e0', 'e1'), 'pc_d2': ('e1', 'e2'), 'pc_d3': ('e2', 'u'),
        'pc_l5a': ('h1', 'u'), 'pc_l5': ('h1', 'lg0', 'lg1', 'lg2'),
        'pc_out': ('vprev', 'corrected_flow', 'lg0', 'lg1', 'lg2'), 'pc_vcopy': ('vprev', 'zidx')}


def hudfix_uses():
    """HUDFIX A.3 / B read protect4 (T# 'hud') in pc_out: it must stay live from hud_anchor to pc_out in the net order"""
    if (HUDFIX_KEEP or HUDFIX_PROTECT) and _os.environ.get('HUDFIX_STAND_ONLY') != '1':
        USES['pc_out'] = USES['pc_out'] + ('protect4',)

_W = None


def weights():
    global _W
    if _W is None:
        _W = json.loads(WEIGHTS.read_text())
    return _W


PC_WB_SPEC = (
    ('l1.dw.bias', 'b', 12, 1), ('l1.dw.weight', 'dw', 12, 9),
    ('l1.pw.bias', 'b', 12, 1), ('l1.pw.weight', 'pw', 12, 12),
    ('d1.dw.bias', 'b', 12, 1), ('d1.dw.weight', 'dw', 12, 9),
    ('d1.pw.bias', 'b', 16, 1), ('d1.pw.weight', 'pw', 16, 12),
    ('d2.dw.bias', 'b', 16, 1), ('d2.dw.weight', 'dw', 16, 9),
    ('d2.pw.bias', 'b', 16, 1), ('d2.pw.weight', 'pw', 16, 16),
    ('d3.dw.bias', 'b', 16, 1), ('d3.dw.weight', 'dw', 16, 9),
    ('d3.pw.bias', 'b', 16, 1), ('d3.pw.weight', 'pw', 16, 16),
    ('up.bias', 'b', 12, 1), ('up.weight', 'pw', 12, 16),
    ('l5.dw.bias', 'b', 12, 1), ('l5.dw.weight', 'dw', 12, 9),
    ('l5.pw.bias', 'b', 12, 1), ('l5.pw.weight', 'pw', 12, 12),
    ('head.bias', 'b', 12, 1), ('head.weight', 'pw', 12, 12),
)


def _wb_layout():
    offs, at = {}, 0
    for key, _, cout, cols in PC_WB_SPEC:
        offs[key] = at
        at += 4 * cout * cols
    return offs, (at + 255) & ~255


PC_WB_OFFS, PC_WB_BYTES = _wb_layout()


def pack_pc_wb(W=None):
    """Pack l1..head weights as FP32 uint32 words matching PC_WB_OFFS (shared by vq2zf and C2)."""
    import numpy as np
    if W is None:
        W = weights()
    buf = np.zeros(PC_WB_BYTES // 4, dtype='<f4')
    for key, kind, cout, cols in PC_WB_SPEC:
        raw = W[key] if key in W else W[key.replace('.', '__')]
        a = np.asarray(raw, dtype='<f4')
        if kind == 'b':
            assert a.shape == (cout,), (key, a.shape)
            flat = a
        elif kind == 'dw':
            assert a.shape == (cout, 1, 3, 3), (key, a.shape)
            flat = a[:, 0].reshape(cout, 9).T.reshape(-1)
        else:
            assert a.shape == (cout, cols, 1, 1), (key, a.shape)
            flat = a[:, :, 0, 0].T.reshape(-1)
        i0 = PC_WB_OFFS[key] // 4
        buf[i0:i0 + len(flat)] = flat
    return buf.view('<u4')


def lit(v):
    """an FP32 weight as an IR literal (exact)"""
    return f(struct.unpack('<f', struct.pack('<f', float(v)))[0])


# ------------------------------------------------------------------------------------------------------- helpers
def _mx(k, a, b): return k.v(f'call float @llvm.maxnum.f32(float {a},float {b})')
def _mn(k, a, b): return k.v(f'call float @llvm.minnum.f32(float {a},float {b})')
def _relu(k, a): return _mx(k, a, f(0))


def _setup(k, s, vel=False):
    k.decls = DECLS
    g = k.desc(s['gtable'])
    zuse = k.v(f'extractelement <4 x i32> {g},i32 1')
    scale = k.cast('bitcast', k.v(f'extractelement <4 x i32> {g},i32 2'), 'i32', 'float')
    if vel and 'gwide' in s:
        _wide_setup(k, s, scale)
    return scale


DW, DH = FW, FH         # display grid (gmv.DW / DH)


def _wide_setup(k, s, scale):
    """F4: the gv_wide parameters of this frame, all scalar (SGPRs, no VGPR held over the pass): ptable flags.z / .w =
    size / display of the velocity T# per axis as FP32 bits (canvas_live.h computes them as gmv_splat_w does:
    (float)w * (1.f / 1920)), 0 = not a gv_wide frame; the decode gwide {ax, ay, bx, by}; the last texel of the T#"""
    pf = k.desc(s['ptable'])
    sxb = k.v(f'extractelement <4 x i32> {pf},i32 2')
    syb = k.v(f'extractelement <4 x i32> {pf},i32 3')
    wd = k.desc(s['gwide'])
    a = [k.cast('bitcast', k.v(f'extractelement <4 x i32> {wd},i32 {j}'), 'i32', 'float') for j in range(4)]
    t2 = k.v(f'extractelement <8 x i32> {k.desc(s["gtable"] + 32, 8)},i32 2')
    k.vw = dict(on=k.compare('ne', sxb, 0), ax=a[0], ay=a[1], bx=a[2], by=a[3],
                sx=k.cast('bitcast', sxb, 'i32', 'float'), sy=k.cast('bitcast', syb, 'i32', 'float'),
                hx=k.op('and', t2, 16383), hy=k.op('and', k.op('lshr', t2, 14), 16383), scale=scale)


def _vdesc(k, s, name):
    j = [n for n, _, _ in PC_BUFFERS].index(name)
    return k.desc(s['ptable'] + 128 + 16 * j)


def _ldf(k, d, byte):
    return k.v(f'call float @llvm.amdgcn.raw.buffer.load.f32(<4 x i32> {d},i32 {byte},i32 0,i32 0)')


def _stf(k, d, byte, value):
    k.e(f'  call void @llvm.amdgcn.raw.buffer.store.f32(float {value},<4 x i32> {d},i32 {byte},i32 0,i32 0)')


def _ldh(k, d, byte):
    bits = k.v(f'call i16 @llvm.amdgcn.raw.buffer.load.i16(<4 x i32> {d},i32 {byte},i32 0,i32 0)')
    return k.cast('fpext', k.cast('bitcast', bits, 'i16', 'half'), 'half', 'float')


def _sth(k, d, byte, value):
    bits = k.cast('bitcast', k.cast('fptrunc', value, 'float', 'half'), 'half', 'i16')
    k.e(f'  call void @llvm.amdgcn.raw.buffer.store.i16(i16 {bits},<4 x i32> {d},i32 {byte},i32 0,i32 0)')


def _tloc(name, c):
    groups, n = TENSORS[name]
    for buf, c0, cnt in groups:
        if c0 <= c < c0 + cnt:
            return buf, (c - c0) * n
    raise KeyError((name, c))


def act_ld(k, s, name, c, i):
    buf, base = _tloc(name, c)
    return _ldh(k, _vdesc(k, s, buf), k.op('shl', k.op('add', i, base), 1))


def act_st(k, s, name, c, i, value):
    buf, base = _tloc(name, c)
    _sth(k, _vdesc(k, s, buf), k.op('shl', k.op('add', i, base), 1), value)


def _ld4h(k, d, byte):
    v = k.v(f'call <2 x i32> @llvm.amdgcn.raw.buffer.load.v2i32(<4 x i32> {d},i32 {byte},i32 0,i32 0)')
    w0 = k.v(f'extractelement <2 x i32> {v},i32 0')
    w1 = k.v(f'extractelement <2 x i32> {v},i32 1')
    h16 = (k.cast('trunc', w0, 'i32', 'i16'), k.cast('trunc', k.op('lshr', w0, 16), 'i32', 'i16'),
           k.cast('trunc', w1, 'i32', 'i16'), k.cast('trunc', k.op('lshr', w1, 16), 'i32', 'i16'))
    return [k.cast('fpext', k.cast('bitcast', h, 'i16', 'half'), 'half', 'float') for h in h16]


def _st4h(k, d, byte, vals):
    u = [k.cast('zext', k.cast('bitcast', k.cast('fptrunc', v, 'float', 'half'), 'half', 'i16'), 'i16', 'i32')
         for v in vals]
    w0 = k.op('or', u[0], k.op('shl', u[1], 16))
    w1 = k.op('or', u[2], k.op('shl', u[3], 16))
    p0 = k.v(f'insertelement <2 x i32> poison,i32 {w0},i32 0')
    p1 = k.v(f'insertelement <2 x i32> {p0},i32 {w1},i32 1')
    k.e(f'  call void @llvm.amdgcn.raw.buffer.store.v2i32(<2 x i32> {p1},<4 x i32> {d},i32 {byte},i32 0,i32 0)')


def act_ld_vec(k, s, name, chans, i):
    if name == 'h0':
        return [act_ld(k, s, name, c, i) for c in range(chans)]
    (buf, c0, cnt), = TENSORS[name][0]
    n = TENSORS[name][1]
    assert c0 == 0 and cnt == chans and chans % 4 == 0
    d = _vdesc(k, s, buf)
    out = []
    for g in range(chans // 4):
        off = k.op('shl', k.op('add', i, g * n), 3)
        out.extend(_ld4h(k, d, off))
    return out


def act_st_vec(k, s, name, i, vals):
    (buf, c0, cnt), = TENSORS[name][0]
    n = TENSORS[name][1]
    chans = len(vals)
    assert c0 == 0 and cnt == chans and chans % 4 == 0
    d = _vdesc(k, s, buf)
    for g in range(chans // 4):
        off = k.op('shl', k.op('add', i, g * n), 3)
        _st4h(k, d, off, vals[4 * g:4 * g + 4])


def _img_load(k, t, x, y, mask=15):
    return k.v(f'call <4 x float> @llvm.amdgcn.image.load.2d.v4f32.i32(i32 {mask},i32 {x},i32 {y},<8 x i32> {t},i32 0,i32 0)')


def _img_sample(k, t, u, v, mask=15):
    sam = k.desc(224)
    return k.v(f'call <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 {mask},float {u},float {v},<8 x i32> {t},'
               f'<4 x i32> {sam},i1 false,i32 0,i32 0)')


def _clean(k, v, scale):
    """core.to_gpu (nan_to_num(v, 0, 0, 0).clamp(+-1024)): NaN and +-inf -> 0, finite clamped +-1024, then the
    per-title scale (1 on CUSA08519): v_med3, the select (v_cmp_lt |v| < inf, |.| a free source modifier, +
    v_cndmask: med3 / min / max alone return -1024 for a NaN), v_mul"""
    return k.fm(k.sel(k.compare('olt', k.fn('fabs', v), f(INF), 'float'), k.clampf(v, -1024, 1024), f(0)), scale)


def _vel(k, s, px, py, scale):
    w = getattr(k, 'vw', None)
    if w is None:
        c = _img_load(k, k.desc(s['gtable'] + 32, 8), px, py, 3)
        return _clean(k, k.channel(c, 0), scale), _clean(k, k.channel(c, 1), scale)
    # F4: uniform branch on ptable flags.z. Standard: the same load at (px, py) and clean x scale as without it.
    # gv_wide: gmv_splat_w's texel (floor((p + .5) * size / display), clamped) and decode a * raw + b, clean x 1
    k.blocks = getattr(k, 'blocks', 0) + 1
    n = k.blocks
    t = k.desc(s['gtable'] + 32, 8)
    k.e(f'  br i1 {w["on"]},label %vw{n},label %vs{n}')
    k.e(f'vw{n}:')
    tx, ty = _texel(k, w, px, py)
    cw = _img_load(k, t, tx, ty, 3)
    wx = _clean1(k, k.fa(k.fm(k.channel(cw, 0), w['ax']), w['bx']))
    wy = _clean1(k, k.fa(k.fm(k.channel(cw, 1), w['ay']), w['by']))
    k.e(f'  br label %vj{n}')
    k.e(f'vs{n}:')
    c = _img_load(k, t, px, py, 3)
    sx, sy = _clean(k, k.channel(c, 0), scale), _clean(k, k.channel(c, 1), scale)
    k.e(f'  br label %vj{n}')
    k.e(f'vj{n}:')
    return (k.v(f'phi float [{wx},%vw{n}],[{sx},%vs{n}]'), k.v(f'phi float [{wy},%vw{n}],[{sy},%vs{n}]'))


def _vel_n(k, s, pts, scale):
    """_vel at several pixels with ONE uniform F4 branch: every load of a side is issued before the first use (one
    memory round trip for all of them). Per pixel exactly _vel's arithmetic (same load, same decode / clean)."""
    w = getattr(k, 'vw', None)
    t = k.desc(s['gtable'] + 32, 8)
    if w is None:
        cs = [_img_load(k, t, px, py, 3) for px, py in pts]
        return [(_clean(k, k.channel(c, 0), scale), _clean(k, k.channel(c, 1), scale)) for c in cs]
    k.blocks = getattr(k, 'blocks', 0) + 1
    n = k.blocks
    k.e(f'  br i1 {w["on"]},label %vw{n},label %vs{n}')
    k.e(f'vw{n}:')
    cws = [_img_load(k, t, *_texel(k, w, px, py), 3) for px, py in pts]
    ws = [(_clean1(k, k.fa(k.fm(k.channel(c, 0), w['ax']), w['bx'])),
           _clean1(k, k.fa(k.fm(k.channel(c, 1), w['ay']), w['by']))) for c in cws]
    k.e(f'  br label %vj{n}')
    k.e(f'vs{n}:')
    css = [_img_load(k, t, px, py, 3) for px, py in pts]
    ss = [(_clean(k, k.channel(c, 0), scale), _clean(k, k.channel(c, 1), scale)) for c in css]
    k.e(f'  br label %vj{n}')
    k.e(f'vj{n}:')
    return [tuple(k.v(f'phi float [{wv[j]},%vw{n}],[{sv[j]},%vs{n}]') for j in range(2)) for wv, sv in zip(ws, ss)]


def _texel(k, w, px, py):
    """gmv_splat_w's texel of display pixel p: floor((p + .5) * size / display) clamped to [0, size - 1]; trunc in place of
    floor (equal after the clamp: only (-1, 0) differs and goes to 0 both ways)"""
    fx = k.fm(k.fa(k.cf(px), f(.5)), w['sx'])
    fy = k.fm(k.fa(k.cf(py), f(.5)), w['sy'])
    return (k.clip(k.cast('fptosi', fx, 'float', 'i32'), 0, w['hx']),
            k.clip(k.cast('fptosi', fy, 'float', 'i32'), 0, w['hy']))


def _clean1(k, v):
    """_clean at scale 1 (gv_wide: the decode gives display px; gmv_splat_w has no title scale)"""
    return k.sel(k.compare('olt', k.fn('fabs', v), f(INF), 'float'), k.clampf(v, -1024, 1024), f(0))


def _lz(k, z):
    """core.lz: log2 of reverse-Z depth (bigger = nearer), z <= 0 -> -30"""
    pos = k.compare('ogt', z, f(0), 'float')
    return k.sel(pos, k.fn('log2', _mx(k, z, f(1e-9))), f(-30))


def _zfull(k, s, px, py):
    """the game's depth (full res) as reverse Z"""
    c = _img_load(k, k.desc(s['ztex'], 8), px, py, 1)
    z = k.channel(c, 0)
    rev = k.v(f'extractelement <4 x i32> {k.desc(s["zflags"])},i32 2')
    return k.sel(k.compare('ne', rev, 0), z, k.fs(f(1), z))


def _near(k, q, n):
    """grid_sample nearest + border on a pixel coordinate -> i32"""
    return k.cast('fptosi', k.fn('rint', k.clampf(q, 0, n - 1)), 'float', 'i32')


def _q8(k, c):
    if not Q8:
        return c
    return k.fm(k.fn('floor', k.fa(k.fm(k.clampf(c, 0, 1), f(255)), f(.5))), f(1 / 255))


def _rgb(k, name, X, Y):
    """bilinear sample of 'a' / 'b' at pixel coordinate (X, Y), q8"""
    from emit import TEXTURES
    if name == 'a' and getattr(k, 'ay', False):      # pc-lite: A as Y + CoCg (emit.IR.tex_ay)
        u = k.fa(k.fm(X, f(1 / FW)), f(.5 / FW))
        v = k.fa(k.fm(Y, f(1 / FH)), f(.5 / FH))
        c = k.tex('a', u, v, True)
        return [_q8(k, k.channel(c, j)) for j in range(3)]
    t = k.desc(TEXTURES[name], 8)
    u = k.fa(k.fm(X, f(1 / FW)), f(.5 / FW))           # one v_mad each
    v = k.fa(k.fm(Y, f(1 / FH)), f(.5 / FH))
    c = _img_sample(k, t, u, v, 7)
    return [_q8(k, k.channel(c, j)) for j in range(3)]


def _rgb_uv(k, name, u, v):
    from emit import TEXTURES
    if name == 'a' and getattr(k, 'ay', False):
        c = k.tex('a', u, v, True)
        return [_q8(k, k.channel(c, j)) for j in range(3)]
    c = _img_sample(k, k.desc(TEXTURES[name], 8), u, v, 7)
    return [_q8(k, k.channel(c, j)) for j in range(3)]


def _rgb_at(k, name, px, py):
    from emit import TEXTURES
    if name == 'a' and getattr(k, 'ay', False):
        c = k.tex('a', px, py)
        return [_q8(k, k.channel(c, j)) for j in range(3)]
    c = _img_load(k, k.desc(TEXTURES[name], 8), px, py, 7)
    return [_q8(k, k.channel(c, j)) for j in range(3)]


def _mad3(k, a, b):
    """mean over RGB of |a - b|"""
    d = [k.fn('fabs', k.fs(p, q)) for p, q in zip(a, b)]
    return k.fm(k.fa(k.fa(d[0], d[1]), d[2]), f(1 / 3))


def _reset_gate(k, w, h, label='work'):
    return k.init(w, h, 1, 'reset_flag', label=label)


def geometry(k, s, px, py, X, Y, vA, scale):
    """sample positions of pixel p: q1 = p - .5 vB(p), q2 = p - .5 vB(n1), b1 = q1 + vB(n1), b2 = q2 + vB(n2),
    a1 = p + .5 vA, d / e = 4 x the bilinear corrected_flow (B splat: A at p + d, B at p - d; A splat: A at p - e).
    vq2: A's vector (va_pixel, 4 vprev loads) first: its loads do not depend on the game vector chain and must not
    wait behind the uniform branches of the three _vel reads (each closes a basic block; the loads after them were
    one more memory round trip since F4). Same values, only the order of independent loads. Not in the pc-lite _y
    variants (pc_feat_y spills with it: 64 VGPRs + scratch)."""
    early = va_bilinear() and not getattr(k, 'ay', False)
    if early:
        vA = va_pixel(k, s, px, py, scale)
    vx, vy = _vel(k, s, px, py, scale)
    q1x, q1y = k.fs(X, k.fm(vx, f(.5))), k.fs(Y, k.fm(vy, f(.5)))
    n1x, n1y = _near(k, q1x, FW), _near(k, q1y, FH)
    v1x, v1y = _vel(k, s, n1x, n1y, scale)
    q2x, q2y = k.fs(X, k.fm(v1x, f(.5))), k.fs(Y, k.fm(v1y, f(.5)))
    n2x, n2y = _near(k, q2x, FW), _near(k, q2y, FH)
    v2x, v2y = _vel(k, s, n2x, n2y, scale)
    if va_bilinear() and not early:
        vA = va_pixel(k, s, px, py, scale)
    g = dict(q1=(q1x, q1y), q2=(q2x, q2y), n1=(n1x, n1y), n2=(n2x, n2y), b1=(k.fa(q1x, v1x), k.fa(q1y, v1y)),
             b2=(k.fa(q2x, v2x), k.fa(q2y, v2y)), a1=(k.fa(X, k.fm(vA[0], f(.5))), k.fa(Y, k.fm(vA[1], f(.5)))))
    return g


def va_pixel(k, s, px, py, scale):
    """A's vector at pixel p, bilinear between the cell centres (F.interpolate x4, align_corners False: source
    (p + .5) / 4 - .5, clamped to the grid)"""
    out = []
    sx = k.fs(k.fm(k.fa(k.cf(px), f(.5)), f(.25)), f(.5))
    sy = k.fs(k.fm(k.fa(k.cf(py), f(.5)), f(.25)), f(.5))
    sx, sy = _mx(k, sx, f(0)), _mx(k, sy, f(0))
    x0 = k.cast('fptosi', k.fn('floor', sx), 'float', 'i32')
    y0 = k.cast('fptosi', k.fn('floor', sy), 'float', 'i32')
    fx, fy = k.fs(sx, k.cf(x0)), k.fs(sy, k.cf(y0))
    x1, y1 = k.clip(k.op('add', x0, 1), 0, QW - 1), k.clip(k.op('add', y0, 1), 0, QH - 1)
    x0, y0 = k.clip(x0, 0, QW - 1), k.clip(y0, 0, QH - 1)
    v = [_vprev(k, s, k.op('add', k.op('mul', yy, QW), xx), scale) for yy, xx in ((y0, x0), (y0, x1), (y1, x0), (y1, x1))]
    gx, gy = k.fs(f(1), fx), k.fs(f(1), fy)
    for c in range(2):
        out.append(k.fa(k.fm(gy, k.fa(k.fm(gx, v[0][c]), k.fm(fx, v[1][c]))),
                        k.fm(fy, k.fa(k.fm(gx, v[2][c]), k.fm(fx, v[3][c])))))
    return out


def depths(k, s, g):
    """(zBq1, zBq2, zAb1, zAb2, zAa1) log2: B's full-res depth at the nearest pixel, A's near depth of its cell"""
    zq1 = _lz(k, _zfull(k, s, *g['n1']))
    zq2 = _lz(k, _zfull(k, s, *g['n2']))

    def za(q):
        ix, iy = _near(k, q[0], FW), _near(k, q[1], FH)
        cell = k.op('add', k.op('mul', k.op('lshr', iy, 2), QW), k.op('lshr', ix, 2))
        return _lz(k, k.read('depth_a', cell))
    return zq1, zq2, za(g['b1']), za(g['b2']), za(g['a1'])


# streaming order of the 10 distinct candidates (pairs adjacent, so few are live at once)
STREAM = ('WB1', 'WB2', 'WAB2', 'WAB1', 'WA1', 'A0', 'B0', 'SA', 'SB', 'SAA')


def stream(k, s, px, py, X, Y, g, sink, cf=None):
    """sample the candidates in STREAM order, sink(name, rgb) after each; cf: corrected_flow at p if the caller
    sampled it already (pc_out HUDFIX)"""
    from emit import TEXTURES
    u0 = k.fa(k.fm(X, f(1 / FW)), f(.5 / FW))
    v0 = k.fa(k.fm(Y, f(1 / FH)), f(.5 / FH))
    if cf is None:
        cf = _img_sample(k, k.desc(TEXTURES['corrected'], 8), u0, v0)
    # corrected_flow is in quarter cells: x 4 px, / W -> one v_mad per coordinate
    for n in STREAM:
        if n == 'WB1':
            c = _rgb(k, 'b', *g['q1'])
        elif n == 'WB2':
            c = _rgb(k, 'b', *g['q2'])
        elif n == 'WAB1':
            c = _rgb(k, 'a', *g['b1'])
        elif n == 'WAB2':
            c = _rgb(k, 'a', *g['b2'])
        elif n == 'WA1':
            c = _rgb(k, 'a', *g['a1'])
        elif n == 'A0':
            c = _rgb_at(k, 'a', px, py)
        elif n == 'B0':
            c = _rgb_at(k, 'b', px, py)
        elif n in ('SA', 'SB'):
            sg = 4 if n == 'SA' else -4
            c = _rgb_uv(k, 'a' if n == 'SA' else 'b', k.fa(k.fm(k.channel(cf, 0), f(sg / FW)), u0),
                        k.fa(k.fm(k.channel(cf, 1), f(sg / FH)), v0))
        else:
            c = _rgb_uv(k, 'a', k.fa(k.fm(k.channel(cf, 2), f(-4 / FW)), u0), k.fa(k.fm(k.channel(cf, 3), f(-4 / FH)), v0))
        sink(n, c)


def _vprev(k, s, cell, scale):
    d = _vdesc(k, s, 'vprev')
    b = k.op('shl', cell, 2)
    del scale                      # pc_vcopy stored the cleaned, scaled (gv_wide: decoded) vector
    return _ldh(k, d, b), _ldh(k, d, k.op('add', b, 2))


def _cell(k, x, y, dx, dy, w=QW, h=QH):
    xx = k.clip(k.op('add', x, dx), 0, w - 1)
    yy = k.clip(k.op('add', y, dy), 0, h - 1)
    return k.op('add', k.op('mul', yy, w), xx)


def _inside(k, x, y, dx, dy, w, h):
    xx, yy = k.op('add', x, dx), k.op('add', y, dy)
    return k.op('and', k.compare('ult', xx, w), k.compare('ult', yy, h), 'i1')


# ------------------------------------------------------------------------------------------------------- passes
TW, TH = 64, 4          # one wave = 64 x 4 pixels = 16 cells x 1 row of cells; lane = one pixel row of a cell
TGX = FW // TW


def _tile(k, s, swz=False):
    """lane l: cell column l % 16 of the tile, pixel row l // 16 of that cell; the lane walks the 4 pixels of its row.
    swz (pc_feat): cell column (l & 7) | (l >> 5) << 3, pixel row (l >> 3) & 3, so the 4 row lanes of a cell are
    L, L ^ 8, L ^ 16, L ^ 24 inside one 32-lane half (ds_swizzle reach; _swz_reduce). The wave covers the same 64 x 4
    pixels either way. Returns (pixel x of the row start, pixel y, cell index)"""
    k.gx, k.gy = TGX * (FH // TH), 1
    reset = k.read('reset_flag', 0)
    k.e(f'  br i1 {k.compare("oeq", reset, f(0), "float")},label %work,label %exit')
    k.e('work:')
    tx, ty = k.op('urem', '%gx', TGX), k.op('udiv', '%gx', TGX)
    if swz:
        c = k.op('or', k.op('and', '%tid', 7), k.op('shl', k.op('lshr', '%tid', 5), 3))
        r = k.op('and', k.op('lshr', '%tid', 3), 3)
    else:
        c, r = k.op('and', '%tid', 15), k.op('lshr', '%tid', 4)
    cx = k.op('add', k.op('shl', tx, 4), c)
    px0 = k.op('shl', cx, 2)
    py = k.op('add', k.op('shl', ty, 2), r)
    i = k.op('add', k.op('mul', ty, QW), cx)
    return px0, py, i


def _lds_put(k, vals, j0):
    """value j0 + j of lane l at LDS float 64 (j0 + j) + l"""
    k.lds = True
    k.lds_floats = max(getattr(k, 'lds_floats', 0), 64 * (j0 + len(vals)))
    for j, v in enumerate(vals):
        k.lds_store(k.op('add', '%tid', 64 * (j0 + j)), v)


def _reduce_finish(k, ops):
    """after _lds_put of len(ops) values: barrier, then the leader lanes 0..15 (row 0 of each cell) sum / max the 4 row
    lanes l, l + 16, l + 32, l + 48 and continue; the others exit"""
    k.barrier()
    k.e(f'  br i1 {k.compare("ult", "%tid", 16)},label %red_lead,label %exit')
    k.e('red_lead:')
    out = []
    for j, op in enumerate(ops):
        acc = None
        for d in (0, 16, 32, 48):
            v = k.lds_load(k.op('add', '%tid', 64 * j + d))
            acc = v if acc is None else (k.fa(acc, v) if op == 'add' else _mx(k, acc, v))
        out.append(acc)
    return out


# ds_swizzle bit-mask mode inside each 32-lane half: lane j reads lane ((j & 31) | 0) ^ m
SWZ_XOR = {m: 0x1f | (m << 10) for m in (8, 16, 24)}


def _swz(k, v, m):
    b = k.cast('bitcast', v, 'float', 'i32')
    return k.cast('bitcast', k.v(f'call i32 @llvm.amdgcn.ds.swizzle(i32 {b},i32 {SWZ_XOR[m]})'), 'i32', 'float')


def _swz_reduce(k, vals, ops):
    """the swizzled _tile's per-cell reduction in registers, no LDS: the leader lane L (row 0, L & 24 == 0) gets
    ((v(L) op v(L ^ 8)) op v(L ^ 16)) op v(L ^ 24) = rows 0, 1, 2, 3 in the order of _reduce_finish (bit for bit); the
    other lanes get values nobody reads. Every lane of the wave must be active (uniform code)."""
    out = []
    for v, op in zip(vals, ops):
        acc = v
        for m in (8, 16, 24):
            w = _swz(k, v, m)
            acc = k.fa(acc, w) if op == 'add' else _mx(k, acc, w)
        out.append(acc)
    return out


def _reduce(k, vals, ops):
    _lds_put(k, vals, 0)
    return _reduce_finish(k, ops)


def pc_cell(k, s):
    """speed4: the 4 pixels of the lane's row unrolled (was k.accumulate: a loop with one memory round trip per pixel):
    the 4 depth loads, the 4 game-vector loads (_vel_n: one uniform F4 branch for all 4) and the gmv_key load are
    issued together, one wait. Same values and the same order of operations as the loop (acc = (acc op v) + 0.0 per
    pixel, as accumulate's back edge), so bit for bit"""
    scale = _setup(k, s, vel=True)
    px0, py, i = _tile(k, s)
    kd = k.desc(s['gtable'] + 64)
    key = k.v(f'call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> {kd},i32 {k.op("shl", i, 2)},i32 0,i32 0)')
    pxs = [k.op('add', px0, it) for it in range(4)]
    zrs = [_zfull(k, s, px, py) for px in pxs]
    vel = _vel_n(k, s, [(px, py) for px in pxs], scale)
    a = [f(0), f(0), f(-1e30)]
    for zr, (vx, vy) in zip(zrs, vel):
        z = _lz(k, zr)
        a = [k.v(f'fadd float {v},0.0') for v in (k.fa(a[0], vx), k.fa(a[1], vy), _mx(k, a[2], z))]
    sx, sy, zc = _reduce(k, a, ['add', 'add', 'max'])
    hole = k.sel(k.compare('eq', key, 0), f(1), f(0))
    d = _vdesc(k, s, 'cellstat')
    b = k.op('shl', i, 4)
    for j, v in enumerate((k.fm(sx, f(1 / 16)), k.fm(sy, f(1 / 16)), zc, hole)):
        _stf(k, d, k.op('add', b, 4 * j), v)
    k.e(f'  call void @llvm.amdgcn.raw.buffer.store.i32(i32 0,<4 x i32> {kd},i32 {k.op("shl", i, 2)},i32 0,i32 0)')


def _splat_d(k, s, src, scale):
    """A's splat displacement of cell src in quarter cells: -vA / 4 (gmv_splat's D for the vector -vA), 0 if |.| >= VMAX"""
    vx, vy = _vprev(k, s, src, scale)
    nx, ny = k.fs(f(0), vx), k.fs(f(0), vy)
    ok = k.op('and', k.compare('olt', k.fn('fabs', nx), f(VMAX), 'float'),
              k.compare('olt', k.fn('fabs', ny), f(VMAX), 'float'), 'i1')
    return k.sel(ok, k.fm(nx, f(.25)), f(0)), k.sel(ok, k.fm(ny, f(.25)), f(0))


def pc_splat(k, s):
    scale = _setup(k, s)
    i, x, y = _reset_gate(k, QW, QH)
    kd = k.desc(s['gtable'] + 64)
    dx, dy = _splat_d(k, s, i, scale)
    z = k.clampf(k.read('depth_a', i), 0, 1)
    zq = k.cast('fptosi', k.fm(z, f(16382)), 'float', 'i32')
    key = k.op('or', k.op('shl', k.op('add', zq, 1), KEY_SHIFT), i)
    mx = k.fa(k.cf(x), k.fm(dx, f(.5)))
    my = k.fa(k.cf(y), k.fm(dy, f(.5)))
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
            k.v(f'call i32 @llvm.amdgcn.raw.buffer.atomic.umax.i32(i32 {key},<4 x i32> {kd},'
                f'i32 {k.op("shl", dst, 2)},i32 0,i32 0)')
            k.e(f'  br label %after_{tag}')
            k.e(f'after_{tag}:')


def pc_resolve(k, s):
    scale = _setup(k, s)
    i, x, y = _reset_gate(k, QW, QH)
    kd = k.desc(s['gtable'] + 64)
    key = k.v(f'call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> {kd},i32 {k.op("shl", i, 2)},i32 0,i32 0)')
    hole = k.compare('eq', key, 0)
    k.e(f'  br i1 {hole},label %fill,label %have')
    k.e('fill:')
    best = '-1'
    for r in range(1, RINGS + 1):
        for dy in (-r, 0, r):
            for dx in (-r, 0, r):
                if dx == 0 and dy == 0:
                    continue
                xx, yy = k.op('add', x, dx), k.op('add', y, dy)
                inside = k.op('and', k.compare('ult', xx, QW), k.compare('ult', yy, QH), 'i1')
                p = k.op('add', k.op('mul', k.clip(yy, 0, QH - 1), QW), k.clip(xx, 0, QW - 1))
                n = k.v(f'call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> {kd},i32 {k.op("shl", p, 2)},i32 0,i32 0)')
                n = k.sel(k.op('and', inside, k.compare('ne', n, 0), 'i1'), n, '-1', 'i32')
                best = k.v(f'call i32 @llvm.umin.i32(i32 {best},i32 {n})')
    found = k.compare('ne', best, '-1')
    fkey = k.sel(found, best, i, 'i32')
    k.e('  br label %have_join')
    k.e('have:')
    k.e('  br label %have_join')
    k.e('have_join:')
    wkey = k.v(f'phi i32 [{fkey},%fill],[{key},%have]')
    is_hole = k.v('phi float [1.0,%fill],[0.0,%have]')
    src = k.v(f'call i32 @llvm.umin.i32(i32 {k.op("and", wkey, (1 << KEY_SHIFT) - 1)},i32 {QN - 1})')
    dx, dy = _splat_d(k, s, src, scale)
    cf = k.vd('corrected_flow')
    b = k.op('shl', i, 4)
    if k.buffers['corrected_flow'].itemsize == 2:      # lowbit (graph.LOWBIT): FP16, element index 4 i + c
        k.store('corrected_flow', k.op('add', k.op('shl', i, 2), 2), k.fm(dx, f(.5)))
        k.store('corrected_flow', k.op('add', k.op('shl', i, 2), 3), k.fm(dy, f(.5)))
    else:
        _stf(k, cf, k.op('add', b, 8), k.fm(dx, f(.5)))
        _stf(k, cf, k.op('add', b, 12), k.fm(dy, f(.5)))
    d = _vdesc(k, s, 'cellstat')
    hb = k.op('add', b, 12)
    _stf(k, d, hb, k.fa(_ldf(k, d, hb), k.fm(is_hole, f(2))))


def _norm(k, ax, ay, bx, by):
    dx, dy = k.fs(ax, bx), k.fs(ay, by)
    return k.fn('sqrt', k.fa(k.fm(dx, dx), k.fm(dy, dy)))


def pc_nbr(k, s):
    """qfeat: nbr_dis = max over the 8 neighbours (replicate) of |v - v(n)|, of pool4 vB and of vAq, / 8 clamped to
    [0, 4]; jump = (max - min of the cell maxima of lz(zB) over the 3x3, -inf padding = in-bounds only) / 4 in [0, 2];
    vq2z: zN = that 3x3 max itself (the local near layer, lz units) in the 4th channel"""
    scale = _setup(k, s)
    i, x, y = _reset_gate(k, QW, QH)
    cs = _vdesc(k, s, 'cellstat')
    vbx = _ldf(k, cs, k.op('shl', i, 4))
    vby = _ldf(k, cs, k.op('add', k.op('shl', i, 4), 4))
    vA = _vprev(k, s, i, scale)
    nb_b, nb_a = f(0), f(0)
    zmax = zmin = None
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            n = _cell(k, x, y, dx, dy)
            zn = _ldf(k, cs, k.op('add', k.op('shl', n, 4), 8))
            zmax = zn if zmax is None else _mx(k, zmax, zn)
            zmin = zn if zmin is None else _mn(k, zmin, zn)
            if dx == 0 and dy == 0:
                continue
            nbx = _ldf(k, cs, k.op('shl', n, 4))
            nby = _ldf(k, cs, k.op('add', k.op('shl', n, 4), 4))
            nb_b = _mx(k, nb_b, _norm(k, vbx, vby, nbx, nby))
            nax, nay = _vprev(k, s, n, scale)
            nb_a = _mx(k, nb_a, _norm(k, vA[0], vA[1], nax, nay))
    nd = _vdesc(k, s, 'nbr')
    b = k.op('shl', i, 3)
    for j, v in enumerate((k.clampf(k.fm(nb_b, f(1 / 8)), 0, 4), k.clampf(k.fm(nb_a, f(1 / 8)), 0, 4),
                           k.clampf(k.fm(k.fs(zmax, zmin), f(.25)), 0, 2), zmax if zfeat() else f(0))):
        _sth(k, nd, k.op('add', b, 2 * j), v)


FEATS = 38
NZ = 7          # vq2z depth features after the 38
# Build-time pc_feat optimization options (all default OFF = 5a33a85 baseline bit for bit):
#   geom1: cache the 5 packed depth coords in LDS during pxc (4 dwords/px/lane) so pxz skips the second geometry()
#   batch: issue independent stream() texture fetches in parallel bursts (5+5 on RGBA8, 3+4+3 on pc-lite _y)
#   wg4:   4-wave workgroup (256 thr = 64 cells = 128x8 px, gx=2025, 1 barrier) so wave 0 runs l0 at 64/64 lanes
PCFEAT_OPTS = dict(geom1=False, batch=False, wg4=False)


def _vprev32(k, s, cell, scale):
    """Single 32-bit raw buffer load of (fp16 vx, fp16 vy) in vprev (halves VMEM ops and live VGPRs vs 2x ushort)."""
    d = _vdesc(k, s, 'vprev')
    b = k.op('shl', cell, 2)
    del scale
    w = k.v(f'call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> {d},i32 {b},i32 0,i32 0)')
    h0 = k.cast('trunc', w, 'i32', 'i16')
    h1 = k.cast('trunc', k.op('lshr', w, 16), 'i32', 'i16')
    return (k.cast('fpext', k.cast('bitcast', h0, 'i16', 'half'), 'half', 'float'),
            k.cast('fpext', k.cast('bitcast', h1, 'i16', 'half'), 'half', 'float'))


def _va_pixel32(k, s, px, py, scale):
    sx = k.fs(k.fm(k.fa(k.cf(px), f(.5)), f(.25)), f(.5))
    sy = k.fs(k.fm(k.fa(k.cf(py), f(.5)), f(.25)), f(.5))
    sx, sy = _mx(k, sx, f(0)), _mx(k, sy, f(0))
    x0 = k.cast('fptosi', k.fn('floor', sx), 'float', 'i32')
    y0 = k.cast('fptosi', k.fn('floor', sy), 'float', 'i32')
    fx, fy = k.fs(sx, k.cf(x0)), k.fs(sy, k.cf(y0))
    x1, y1 = k.clip(k.op('add', x0, 1), 0, QW - 1), k.clip(k.op('add', y0, 1), 0, QH - 1)
    x0, y0 = k.clip(x0, 0, QW - 1), k.clip(y0, 0, QH - 1)
    v = [_vprev32(k, s, k.op('add', k.op('mul', yy, QW), xx), scale) for yy, xx in ((y0, x0), (y0, x1), (y1, x0), (y1, x1))]
    gx, gy = k.fs(f(1), fx), k.fs(f(1), fy)
    return [k.fa(k.fm(gy, k.fa(k.fm(gx, v[0][c]), k.fm(fx, v[1][c]))),
                 k.fm(fy, k.fa(k.fm(gx, v[2][c]), k.fm(fx, v[3][c])))) for c in range(2)]


def _geometry32(k, s, px, py, X, Y, vAc, scale):
    early = va_bilinear() and not getattr(k, 'ay', False)
    if early:
        vA = _va_pixel32(k, s, px, py, scale)
    vx, vy = _vel(k, s, px, py, scale)
    q1x, q1y = k.fs(X, k.fm(vx, f(.5))), k.fs(Y, k.fm(vy, f(.5)))
    n1x, n1y = _near(k, q1x, FW), _near(k, q1y, FH)
    v1x, v1y = _vel(k, s, n1x, n1y, scale)
    q2x, q2y = k.fs(X, k.fm(v1x, f(.5))), k.fs(Y, k.fm(v1y, f(.5)))
    n2x, n2y = _near(k, q2x, FW), _near(k, q2y, FH)
    v2x, v2y = _vel(k, s, n2x, n2y, scale)
    if va_bilinear() and not early:
        vA = _va_pixel32(k, s, px, py, scale)
    else:
        vA = vA if early else vAc
    return dict(q1=(q1x, q1y), q2=(q2x, q2y), n1=(n1x, n1y), n2=(n2x, n2y),
                b1=(k.fa(q1x, v1x), k.fa(q1y, v1y)), b2=(k.fa(q2x, v2x), k.fa(q2y, v2y)),
                a1=(k.fa(X, k.fm(vA[0], f(.5))), k.fa(Y, k.fm(vA[1], f(.5)))))


def _stream_batched(k, s, px, py, X, Y, g, sink):
    """Issue independent colour fetches in parallel bursts, feeding sink() in exact STREAM order (bit-exact)."""
    from emit import TEXTURES
    u0 = k.fa(k.fm(X, f(1 / FW)), f(.5 / FW))
    v0 = k.fa(k.fm(Y, f(1 / FH)), f(.5 / FH))
    cf = _img_sample(k, k.desc(TEXTURES['corrected'], 8), u0, v0)
    if getattr(k, 'ay', False):
        # pc-lite Y+CoCg: 2 samples per A candidate, so use 3+4+3 bursts to stay <=64 VGPRs
        for n, c in (('WB1', _rgb(k, 'b', *g['q1'])), ('WB2', _rgb(k, 'b', *g['q2'])), ('WAB2', _rgb(k, 'a', *g['b2']))):
            sink(n, c)
        for n, c in (('WAB1', _rgb(k, 'a', *g['b1'])), ('WA1', _rgb(k, 'a', *g['a1'])),
                     ('A0', _rgb_at(k, 'a', px, py)), ('B0', _rgb_at(k, 'b', px, py))):
            sink(n, c)
        c_sa = _rgb_uv(k, 'a', k.fa(k.fm(k.channel(cf, 0), f(4 / FW)), u0), k.fa(k.fm(k.channel(cf, 1), f(4 / FH)), v0))
        c_sb = _rgb_uv(k, 'b', k.fa(k.fm(k.channel(cf, 0), f(-4 / FW)), u0), k.fa(k.fm(k.channel(cf, 1), f(-4 / FH)), v0))
        c_saa = _rgb_uv(k, 'a', k.fa(k.fm(k.channel(cf, 2), f(-4 / FW)), u0), k.fa(k.fm(k.channel(cf, 3), f(-4 / FH)), v0))
        for n, c in (('SA', c_sa), ('SB', c_sb), ('SAA', c_saa)):
            sink(n, c)
        return
    # RGBA8: two 5-fetch bursts (WB1..WA1 + cf in flight, then A0..SAA in flight)
    c_wb1 = _rgb(k, 'b', *g['q1'])
    c_wb2 = _rgb(k, 'b', *g['q2'])
    c_wab2 = _rgb(k, 'a', *g['b2'])
    c_wab1 = _rgb(k, 'a', *g['b1'])
    c_wa1 = _rgb(k, 'a', *g['a1'])
    for n, c in (('WB1', c_wb1), ('WB2', c_wb2), ('WAB2', c_wab2), ('WAB1', c_wab1), ('WA1', c_wa1)):
        sink(n, c)
    c_a0 = _rgb_at(k, 'a', px, py)
    c_b0 = _rgb_at(k, 'b', px, py)
    c_sa = _rgb_uv(k, 'a', k.fa(k.fm(k.channel(cf, 0), f(4 / FW)), u0), k.fa(k.fm(k.channel(cf, 1), f(4 / FH)), v0))
    c_sb = _rgb_uv(k, 'b', k.fa(k.fm(k.channel(cf, 0), f(-4 / FW)), u0), k.fa(k.fm(k.channel(cf, 1), f(-4 / FH)), v0))
    c_saa = _rgb_uv(k, 'a', k.fa(k.fm(k.channel(cf, 2), f(-4 / FW)), u0), k.fa(k.fm(k.channel(cf, 3), f(-4 / FH)), v0))
    for n, c in (('A0', c_a0), ('B0', c_b0), ('SA', c_sa), ('SB', c_sb), ('SAA', c_saa)):
        sink(n, c)


def _pc_feat_opt(k, s, geom1=False, batch=False, wg4=False):
    """Optimized pc_feat variants (bit-exact against baseline pc_feat). All three options compose cleanly."""
    cb = va_bilinear()
    ZF = zfeat()
    assert cb and ZF, 'optimized pc_feat requires vq2z (cb + zfeat)'
    W = weights()
    scale = _setup(k, s, vel=True)
    wg = 256 if wg4 else 64
    k.wg_size = wg
    ncells = wg // 4
    if wg4:
        # 256 threads = 4 waves = 64 cells (32x2 cells = 128x8 px), 15x135 = 2025 WGs exact
        k.gx, k.gy = 2025, 1
        reset = k.read('reset_flag', 0)
        k.e(f'  br i1 {k.compare("oeq", reset, f(0), "float")},label %work,label %exit')
        k.e('work:')
        stx, sty = k.op('urem', '%gx', 15), k.op('udiv', '%gx', 15)
        wid = k.op('lshr', '%tid', 6)
        lane = k.op('and', '%tid', 63)
        wx, wy = k.op('and', wid, 1), k.op('lshr', wid, 1)
        c = k.op('or', k.op('and', lane, 7), k.op('shl', k.op('lshr', lane, 5), 3))
        r = k.op('and', k.op('lshr', lane, 3), 3)
        cx = k.op('add', k.op('add', k.op('shl', stx, 5), k.op('shl', wx, 4)), c)
        cy = k.op('add', k.op('shl', sty, 1), wy)
        px0 = k.op('shl', cx, 2)
        py = k.op('add', k.op('shl', cy, 2), r)
        i = k.op('add', k.op('mul', cy, QW), cx)
        lead = k.compare('eq', k.op('and', lane, 24), 0)
        slot = k.op('add', k.op('shl', wid, 4), c)
    else:
        px0, py, i = _tile(k, s, swz=True)
        cx, cy = k.op('lshr', px0, 2), k.op('lshr', py, 2)
        lane = '%tid'
        lead = k.compare('eq', k.op('and', lane, 24), 0)
        slot = k.op('or', k.op('and', lane, 7), k.op('shl', k.op('lshr', lane, 5), 3))

    Y = k.cf(py)
    cs = _vdesc(k, s, 'cellstat')
    nd = _vdesc(k, s, 'nbr')
    D = ('WB2', 'WAB1', 'WAB2', 'WA1', 'A0', 'B0', 'SA', 'SB', 'SAA')
    P = {'WAB2': ('WB2', 0), 'WA1': ('WAB1', 1), 'B0': ('A0', 2), 'SB': ('SA', 3), 'SAA': ('SB', 4)}
    npx = 2
    NS = 31

    def pix(it):
        ix = k.op('add', k.op('and', py, 1), k.op('shl', it, 1))
        return ix, k.op('add', px0, ix)

    def lds_st_i32(off, val):
        k.lds_store(off, k.cast('bitcast', val, 'i32', 'float'))

    def lds_ld_i32(off):
        return k.cast('bitcast', k.lds_load(off), 'float', 'i32')

    def pack_coords(it, g):
        def cell_of(q):
            ix, iy = _near(k, q[0], FW), _near(k, q[1], FH)
            return k.op('add', k.op('mul', k.op('lshr', iy, 2), QW), k.op('lshr', ix, 2))
        w0 = k.op('or', g['n1'][0], k.op('shl', g['n1'][1], 16))
        w1 = k.op('or', g['n2'][0], k.op('shl', g['n2'][1], 16))
        cb1, cb2, ca1 = cell_of(g['b1']), cell_of(g['b2']), cell_of(g['a1'])
        w2 = k.op('or', cb1, k.op('shl', cb2, 17))
        w3 = k.op('or', ca1, k.op('shl', k.op('lshr', cb2, 15), 17))
        pbase = k.op('add', '%tid', k.op('mul', it, 4 * wg))
        for j, w in enumerate((w0, w1, w2, w3)):
            lds_st_i32(k.op('add', pbase, j * wg), w)

    def load_depths(it):
        pbase = k.op('add', '%tid', k.op('mul', it, 4 * wg))
        w0, w1, w2, w3 = [lds_ld_i32(k.op('add', pbase, j * wg)) for j in range(4)]
        n1x, n1y = k.op('and', w0, 0xffff), k.op('lshr', w0, 16)
        n2x, n2y = k.op('and', w1, 0xffff), k.op('lshr', w1, 16)
        cb1 = k.op('and', w2, 0x1ffff)
        cb2 = k.op('or', k.op('lshr', w2, 17), k.op('shl', k.op('lshr', w3, 17), 15))
        ca1 = k.op('and', w3, 0x1ffff)
        return (_lz(k, _zfull(k, s, n1x, n1y)), _lz(k, _zfull(k, s, n2x, n2y)),
                _lz(k, k.read('depth_a', cb1)), _lz(k, k.read('depth_a', cb2)), _lz(k, k.read('depth_a', ca1)))

    def body_c(it, a):
        _, px = pix(it)
        X = k.cf(px)
        g = _geometry32(k, s, px, py, X, Y, None, scale)
        if geom1:
            pack_coords(it, g)
        out = list(a)
        held = {}

        def sink(n, c):
            if n == 'WB1':
                held['WB1'] = c
                for j in range(3):
                    out[j] = k.fa(a[j], c[j])
                return
            j = D.index(n)
            out[3 + j] = k.fa(a[3 + j], _mad3(k, c, held['WB1']))
            if n in P:
                o, pj = P[n]
                out[12 + pj] = k.fa(a[12 + pj], _mad3(k, held.pop(o), c))
            if n in ('WB2', 'WAB1', 'A0', 'SA', 'SB'):
                held[n] = c
        if batch:
            _stream_batched(k, s, px, py, X, Y, g, sink)
        else:
            stream(k, s, px, py, X, Y, g, sink)
        return out

    k.lds = True
    coord_floats = (8 * wg) if geom1 else 0
    c_sum_base = coord_floats
    z_sum_base = coord_floats + ncells * 17
    n_park = NS if wg4 else 17
    trash_base = coord_floats + ncells * n_park
    k.lds_floats = trash_base + ncells

    def park_uncond(vals, base_off):
        # Unconditional stores (leaders -> base_off + slot + j*ncells, non-leaders -> trash_base + slot) prevent
        # LLVM from sinking swizzle additions into a branch and blowing VGPRs past 64.
        b0 = k.sel(lead, k.op('add', slot, base_off), k.op('add', slot, trash_base), 'i32')
        step = k.sel(lead, str(ncells), '0', 'i32')
        for j, v in enumerate(_swz_reduce(k, vals, ['add'] * len(vals))):
            off = b0 if j == 0 else k.op('add', b0, k.op('mul', step, j))
            k.lds_store(off, v)

    park_uncond(k.accumulate('pxc', npx, [f(0)] * 17, body_c), c_sum_base)

    # Late hbits: load the 6 cellstat hole flags AFTER pxc (frees 6 VGPRs during pxc)
    iy = k.op('and', py, 3)
    ty_ = k.fa(k.fm(k.cf(iy), f(.25)), f(.625))
    oy = k.op('sub', k.cast('fptosi', k.fn('floor', ty_), 'float', 'i32'), 1)
    fy = k.fs(ty_, k.fn('floor', ty_))
    hbits = '0'
    for dy in (0, 1):
        for dx in (-1, 0, 1):
            n = _cell(k, cx, k.op('add', cy, oy), dx, dy)
            wi = k.cast('fptosi', _ldf(k, cs, k.op('add', k.op('shl', n, 4), 12)), 'float', 'i32')
            hbits = k.op('or', hbits, k.op('shl', wi, 2 * (3 * dy + dx + 1)))

    def hole_up(ix, bit):
        tx = k.fa(k.fm(k.cf(ix), f(.25)), f(.625))
        c0 = k.cast('fptosi', k.fn('floor', tx), 'float', 'i32')
        fx = k.fs(tx, k.cf(c0))

        def h(dx, dy):
            sh = k.op('add', k.op('shl', k.op('add', k.op('add', k.op('mul', dy, 3), c0), dx), 1), bit)
            return k.cf(k.op('and', k.op('lshr', hbits, sh), 1))
        return _q8h(k, k.lerp(k.lerp(h(0, 0), h(1, 0), fx), k.lerp(h(0, 1), h(1, 1), fx), fy))

    zN = _ldh(k, nd, k.op('add', k.op('shl', i, 3), 6))

    def body_z(it, a):
        ix, px = pix(it)
        if geom1:
            zq1, zq2, zab1, zab2, zaa1 = load_depths(it)
        else:
            X = k.cf(px)
            g = _geometry32(k, s, px, py, X, Y, None, scale)
            zq1, zq2, zab1, zab2, zaa1 = depths(k, s, g)

        def zrel(p_, q_):
            return k.clampf(k.fm(k.fs(p_, q_), f(.5)), -2, 2)
        out = [k.fa(a[0], hole_up(ix, 0)), k.fa(a[1], hole_up(ix, 1))]
        for j, (p_, q_) in enumerate(((zq1, zab1), (zq2, zab2), (zq1, zaa1), (zq1, zq2))):
            out.append(k.fa(a[2 + j], zrel(p_, q_)))
        for j, zz in enumerate((zq1, zab1, zaa1)):
            out.append(k.fa(a[6 + j], k.sel(k.compare('olt', zz, f(-29), 'float'), f(1), f(0))))
        for j, zz in enumerate((zq1, zq2, zab1, zab2, zaa1)):
            out.append(k.fa(a[9 + j], zrel(zz, zN)))
        return out

    z_raw = k.accumulate('pxz', npx, [f(0)] * 14, body_z)
    if wg4:
        park_uncond(z_raw, z_sum_base)
        k.barrier()
        k.e(f'  br i1 {k.compare("ult", "%tid", ncells)},label %red_lead,label %exit')
        k.e('red_lead:')
        S = ([k.lds_load(k.op('add', '%tid', c_sum_base + ncells * j)) for j in range(17)] +
             [k.lds_load(k.op('add', '%tid', z_sum_base + ncells * j)) for j in range(14)])
        wid_l = k.op('lshr', '%tid', 4)
        c_l = k.op('and', '%tid', 15)
        wx_l, wy_l = k.op('and', wid_l, 1), k.op('lshr', wid_l, 1)
        cx_l = k.op('add', k.op('add', k.op('shl', stx, 5), k.op('shl', wx_l, 4)), c_l)
        cy_l = k.op('add', k.op('shl', sty, 1), wy_l)
        i_l = k.op('add', k.op('mul', cy_l, QW), cx_l)
        zN_l = _ldh(k, nd, k.op('add', k.op('shl', i_l, 3), 6))
    else:
        z_red = _swz_reduce(k, z_raw, ['add'] * 14)
        k.e(f'  br i1 {lead},label %red_lead,label %exit')
        k.e('red_lead:')
        S = [k.lds_load(k.op('add', slot, c_sum_base + 16 * j)) for j in range(17)] + z_red
        i_l = i
        zN_l = zN

    w0, b0 = W['l0.weight'], W['l0.bias']
    acc = [lit(b0[o]) for o in range(NC)]
    DUP = {11: 9, 12: 10, 18: 17, 21: 20}

    def fold(j, v):
        if j in DUP:
            return
        for o in range(NC):
            w = float(w0[o][j][0][0]) + sum(float(w0[o][d][0][0]) for d, t in DUP.items() if t == j)
            acc[o] = k.fa(acc[o], k.fm(v, lit(w)))
    q16 = lambda v: k.fm(v, f(1 / 8))       # noqa: E731
    q4 = lambda v: k.fm(v, f(.5))           # noqa: E731
    for j in range(3):
        fold(j, k.fs(q16(S[j]), f(.5)))
    d9 = [q4(S[3 + j]) for j in range(9)]
    for j, v in enumerate(d9[:8] + [d9[6], d9[7], d9[8]]):
        fold(3 + j, v)
    p5 = [q4(S[12 + j]) for j in range(5)]
    for j, v in enumerate(p5[:4] + [p5[3], p5[4]]):
        fold(14 + j, v)
    hB, hA = q16(S[17]), q16(S[18])
    for j, v in enumerate((hB, hB, hA)):
        fold(20 + j, v)
    vbx = _ldf(k, cs, k.op('shl', i_l, 4))
    vby = _ldf(k, cs, k.op('add', k.op('shl', i_l, 4), 4))
    nb = [_ldh(k, nd, k.op('add', k.op('shl', i_l, 3), 2 * j)) for j in range(3)]
    vAc_l = _vprev32(k, s, i_l, scale)
    cellf = [k.clampf(k.fm(vbx, f(1 / 32)), -4, 4), k.clampf(k.fm(vby, f(1 / 32)), -4, 4),
             k.clampf(k.fm(vAc_l[0], f(1 / 32)), -4, 4), k.clampf(k.fm(vAc_l[1], f(1 / 32)), -4, 4),
             k.clampf(k.fm(_norm(k, vbx, vby, vAc_l[0], vAc_l[1]), f(1 / 16)), 0, 4)] + nb
    cellf += [q16(S[19 + j]) for j in range(4)] + [q16(S[23 + j]) for j in range(3)]
    for j, v in enumerate(cellf):
        fold(23 + j, v)
    assert 23 + len(cellf) == FEATS
    zc = _ldf(k, cs, k.op('add', k.op('shl', i_l, 4), 8))
    zac = _lz(k, k.read('depth_a', i_l))
    zf = [q16(S[26 + j]) for j in range(5)] + [k.clampf(k.fm(k.fs(zz, zN_l), f(.5)), -2, 2) for zz in (zc, zac)]
    for j, v in enumerate(zf):
        fold(FEATS + j, v)
    for o in range(NC):
        act_st(k, s, 'h0', o, i_l, _relu(k, acc[o]))


def pc_feat(k, s):
    """lane = pixel (16x4 tile, 4 cells): the pixel's 26 contributions (WB1 3, |c - WB1| 9, pairs 5, up-sampled hole
    flags 2, zrel 4, sky 3; vq2z + 5: zrel of zBq1, zBq2, zAb1, zAb2, zAa1 against the cell's zN), summed per cell
    through LDS; the leader lane of each cell adds the cell features (vq2z + zrel(cell max lz(zB), zN), zrel(lz(zAn),
    zN)) and runs l0 (qfeat2 order, then vq.zfeat_cb order), relu -> h0"""
    if any(PCFEAT_OPTS.values()):
        _pc_feat_opt(k, s, **PCFEAT_OPTS)
        return
    W = weights()
    scale = _setup(k, s, vel=True)
    px0, py, i = _tile(k, s, swz=True)
    cx, cy = k.op('lshr', px0, 2), k.op('lshr', py, 2)
    Y = k.cf(py)
    vAc = None if va_bilinear() else _vprev(k, s, i, scale)     # vq2: per-pixel bilinear in geometry
    cs = _vdesc(k, s, 'cellstat')
    # hole flags of the 3 x 2 cells around this pixel row (columns cx-1..cx+1, rows by the row's bilinear pair)
    iy = k.op('and', py, 3)
    ty_ = k.fa(k.fm(k.cf(iy), f(.25)), f(.625))
    oy = k.op('sub', k.cast('fptosi', k.fn('floor', ty_), 'float', 'i32'), 1)
    fy = k.fs(ty_, k.fn('floor', ty_))
    hbits = '0'
    for dy in (0, 1):
        for dx in (-1, 0, 1):
            n = _cell(k, cx, k.op('add', cy, oy), dx, dy)
            wi = k.cast('fptosi', _ldf(k, cs, k.op('add', k.op('shl', n, 4), 12)), 'float', 'i32')
            hbits = k.op('or', hbits, k.op('shl', wi, 2 * (3 * dy + dx + 1)))

    def hole_up(ix, bit):
        tx = k.fa(k.fm(k.cf(ix), f(.25)), f(.625))
        c0 = k.cast('fptosi', k.fn('floor', tx), 'float', 'i32')          # 0 or 1 = column cx-1+c0 of the pair
        fx = k.fs(tx, k.cf(c0))

        def h(dx, dy):
            sh = k.op('add', k.op('shl', k.op('add', k.op('add', k.op('mul', dy, 3), c0), dx), 1), bit)
            return k.cf(k.op('and', k.op('lshr', hbits, sh), 1))
        return _q8h(k, k.lerp(k.lerp(h(0, 0), h(1, 0), fx), k.lerp(h(0, 1), h(1, 1), fx), fy))
    D = ('WB2', 'WAB1', 'WAB2', 'WA1', 'A0', 'B0', 'SA', 'SB', 'SAA')
    P = {'WAB2': ('WB2', 0), 'WA1': ('WAB1', 1), 'B0': ('A0', 2), 'SB': ('SA', 3), 'SAA': ('SB', 4)}

    cb = va_bilinear()          # vq2: the 8 checkerboard pixels of the cell, (x + y) even: 2 per row lane
    npx = 2 if cb else 4

    def pix(it):
        if not cb:
            return it, k.op('add', px0, it)
        ix = k.op('add', k.op('and', py, 1), k.op('shl', it, 1))
        return ix, k.op('add', px0, ix)

    def body_c(it, a):
        _, px = pix(it)
        X = k.cf(px)
        g = geometry(k, s, px, py, X, Y, vAc, scale)
        out = list(a)
        held = {}

        def sink(n, c):
            if n == 'WB1':
                held['WB1'] = c
                for j in range(3):
                    out[j] = k.fa(a[j], c[j])
                return
            j = D.index(n)
            out[3 + j] = k.fa(a[3 + j], _mad3(k, c, held['WB1']))
            if n in P:
                o, pj = P[n]
                out[12 + pj] = k.fa(a[12 + pj], _mad3(k, held.pop(o), c))
            if n in ('WB2', 'WAB1', 'A0', 'SA', 'SB'):
                held[n] = c
        stream(k, s, px, py, X, Y, g, sink)
        return out
    # per-cell sums without the NS x 64 float LDS staging of _reduce_finish (7936 B per wave with vq2z: 8 waves per CU
    # by LDS): swizzle reduction in registers (_swz_reduce, same additions in the same order), then the leader lanes
    # park the NS cell sums in LDS (16 cells x NS floats) until the leader tail reads them (registers are at the 64
    # limit in the depth loop). Unconditional stores: the other lanes write the same slots of a second, never read
    # copy, so the sums cannot sink into a leader branch and hold 3 swizzle results per value at once; one base address
    # + immediate offsets. 2 x 16 x NS floats = 3968 B with vq2z: 16 waves per CU, as the 64 VGPRs allow.
    NS = 26 + (5 if zfeat() else 0)
    lead = k.compare('eq', k.op('and', '%tid', 24), 0)
    slot = k.op('or', k.op('and', '%tid', 7), k.op('shl', k.op('lshr', '%tid', 5), 3))
    base = k.op('add', slot, k.op('mul', k.v(f'call i32 @llvm.umin.i32(i32 {k.op("and", "%tid", 24)},i32 1)'), 16 * NS))
    k.lds = True
    k.lds_floats = 32 * NS

    def park(j0, vals):
        for j, v in enumerate(_swz_reduce(k, vals, ['add'] * len(vals))):
            k.lds_store(k.op('add', base, 16 * (j0 + j)), v)
    park(0, k.accumulate('pxc', npx, [f(0)] * 17, body_c))
    ZF = zfeat()
    nd = _vdesc(k, s, 'nbr')
    zN = _ldh(k, nd, k.op('add', k.op('shl', i, 3), 6)) if ZF else None

    def body_z(it, a):
        ix, px = pix(it)
        X = k.cf(px)
        g = geometry(k, s, px, py, X, Y, vAc, scale)
        zq1, zq2, zab1, zab2, zaa1 = depths(k, s, g)

        def zrel(p_, q_):
            return k.clampf(k.fm(k.fs(p_, q_), f(.5)), -2, 2)
        out = [k.fa(a[0], hole_up(ix, 0)), k.fa(a[1], hole_up(ix, 1))]
        for j, (p_, q_) in enumerate(((zq1, zab1), (zq2, zab2), (zq1, zaa1), (zq1, zq2))):
            out.append(k.fa(a[2 + j], zrel(p_, q_)))
        for j, zz in enumerate((zq1, zab1, zaa1)):
            out.append(k.fa(a[6 + j], k.sel(k.compare('olt', zz, f(-29), 'float'), f(1), f(0))))
        if ZF:          # vq2z: each candidate's source depth against the local near layer
            for j, zz in enumerate((zq1, zq2, zab1, zab2, zaa1)):
                out.append(k.fa(a[9 + j], zrel(zz, zN)))
        return out
    NZP = 5 if ZF else 0
    park(17, k.accumulate('pxz', npx, [f(0)] * (9 + NZP), body_z))
    assert 26 + NZP == NS
    k.e(f'  br i1 {lead},label %red_lead,label %exit')
    k.e('red_lead:')
    S = [k.lds_load(k.op('add', slot, 16 * j)) for j in range(NS)]
    # leader lane: per-cell features, l0
    w0, b0 = W['l0.weight'], W['l0.bias']
    acc = [lit(b0[o]) for o in range(NC)]

    # qfeat2 (nofull) repeats 4 features (SA1 = SA, SB1 = SB diffs and pair, hole q twice): one MAC with the summed weight
    DUP = {11: 9, 12: 10, 18: 17, 21: 20}

    def fold(j, v):
        if j in DUP:
            return
        for o in range(NC):
            w = float(w0[o][j][0][0]) + sum(float(w0[o][d][0][0]) for d, t in DUP.items() if t == j)
            acc[o] = k.fa(acc[o], k.fm(v, lit(w)))
    q16 = lambda v: k.fm(v, f(1 / 8 if cb else 1 / 16))       # noqa: E731  (cell mean)
    q4 = lambda v: k.fm(v, f(.5 if cb else .25))             # noqa: E731  (cell mean x 4)
    for j in range(3):
        fold(j, k.fs(q16(S[j]), f(.5)))
    d9 = [q4(S[3 + j]) for j in range(9)]
    for j, v in enumerate(d9[:8] + [d9[6], d9[7], d9[8]]):
        fold(3 + j, v)
    p5 = [q4(S[12 + j]) for j in range(5)]
    for j, v in enumerate(p5[:4] + [p5[3], p5[4]]):
        fold(14 + j, v)
    hB, hA = q16(S[17]), q16(S[18])
    for j, v in enumerate((hB, hB, hA)):
        fold(20 + j, v)
    vbx = _ldf(k, cs, k.op('shl', i, 4))
    vby = _ldf(k, cs, k.op('add', k.op('shl', i, 4), 4))
    nb = [_ldh(k, nd, k.op('add', k.op('shl', i, 3), 2 * j)) for j in range(3)]
    vAc = _vprev(k, s, i, scale)
    cellf = [k.clampf(k.fm(vbx, f(1 / 32)), -4, 4), k.clampf(k.fm(vby, f(1 / 32)), -4, 4),
             k.clampf(k.fm(vAc[0], f(1 / 32)), -4, 4), k.clampf(k.fm(vAc[1], f(1 / 32)), -4, 4),
             k.clampf(k.fm(_norm(k, vbx, vby, vAc[0], vAc[1]), f(1 / 16)), 0, 4)] + nb
    cellf += [q16(S[19 + j]) for j in range(4)] + [q16(S[23 + j]) for j in range(3)]
    for j, v in enumerate(cellf):
        fold(23 + j, v)
    assert 23 + len(cellf) == FEATS
    if ZF:
        zc = _ldf(k, cs, k.op('add', k.op('shl', i, 4), 8))
        zac = _lz(k, k.read('depth_a', i))
        zf = [q16(S[26 + j]) for j in range(5)] + [k.clampf(k.fm(k.fs(zz, zN), f(.5)), -2, 2) for zz in (zc, zac)]
        for j, v in enumerate(zf):
            fold(FEATS + j, v)
    for o in range(NC):
        act_st(k, s, 'h0', o, i, _relu(k, acc[o]))


def _q8h(k, c):
    """q8 of the up-sampled hole flags (exact multiples of 1/64: always as the training cache)"""
    return k.fm(k.fn('floor', k.fa(k.fm(c, f(255)), f(.5))), f(1 / 255))


def _wb_ld(k, s, off, n):
    assert n % 4 == 0
    d = k.desc(s['pcwb'])
    out = []
    for g in range(0, n, 4):
        o = off if g == 0 else (off + 4 * g if isinstance(off, int) else k.op('add', off, 4 * g))
        vec = k.v(f'call <4 x float> @llvm.amdgcn.s.buffer.load.v4f32(<4 x i32> {d},i32 {o},i32 0)')
        out.extend(k.v(f'extractelement <4 x float> {vec},i32 {j}') for j in range(4))
    return out


def _loop(k, tag, count, initial, body):
    k.e(f'  br label %{tag}_pre')
    k.e(f'{tag}_pre:')
    k.e(f'  br label %{tag}')
    k.e(f'{tag}:')
    it = f'%{tag}_i'
    k.e(f'  {it} = phi i32 [0,%{tag}_pre],[%{tag}_next,%{tag}]')
    acc = [f'%{tag}_a{j}' for j in range(len(initial))]
    phi_idx = []
    for j, (name, value) in enumerate(zip(acc, initial)):
        phi_idx.append(len(k.code))
        k.e(f'  {name} = phi float [{value},%{tag}_pre],[%{tag}_b{j},%{tag}]')
    new = body(it, acc)
    for j, idx in enumerate(phi_idx):
        k.code[idx] = k.code[idx].replace(f'%{tag}_b{j}', new[j])
    k.e(f'  %{tag}_next = add i32 {it},1')
    more = k.compare('ult', f'%{tag}_next', count)
    k.e(f'  br i1 {more},label %{tag},label %{tag}_done')
    k.e(f'{tag}_done:')
    return new


def _dw(k, s, name, chans, x, y, w, h, dil, layer):
    """depthwise 3x3 (zero padding, dilation dil) of every channel -> list"""
    init = _wb_ld(k, s, PC_WB_OFFS[f'{layer}.dw.bias'], chans)
    w0 = PC_WB_OFFS[f'{layer}.dw.weight']

    def step(t, acc):
        kx, ky = k.op('urem', t, 3), k.op('udiv', t, 3)
        dx = k.op('mul', k.op('sub', kx, 1), dil)
        dy = k.op('mul', k.op('sub', ky, 1), dil)
        inside = _inside(k, x, y, dx, dy, w, h)
        n = _cell(k, x, y, dx, dy, w, h)
        ld = act_ld_vec(k, s, name, chans, n)
        wt = _wb_ld(k, s, k.op('add', k.op('mul', t, 4 * chans), w0), chans)
        return [k.fa(acc[c], k.fm(k.sel(inside, ld[c], f(0)), wt[c])) for c in range(chans)]

    return _loop(k, f'dw_{layer}', 9, init, step)


def _pw(k, s, xs, wkey, bkey, cout, relu=True):
    acc = _wb_ld(k, s, PC_WB_OFFS[bkey], cout)
    w0 = PC_WB_OFFS[wkey]
    for c, v in enumerate(xs):
        wc = _wb_ld(k, s, w0 + 4 * cout * c, cout)
        acc = [k.fa(acc[o], k.fm(v, wc[o])) for o in range(cout)]
    return [_relu(k, a) if relu else a for a in acc]


def _block(k, s, src, dst, layer, w, h, cin, cout, dil, residual=False, up=None):
    i, x, y = _reset_gate(k, w, h)
    d = _dw(k, s, src, cin, x, y, w, h, dil, layer)
    o = _pw(k, s, d, f'{layer}.pw.weight', f'{layer}.pw.bias', cout)
    if residual:
        rv = act_ld_vec(k, s, src, cout, i)
        o = [k.fa(rv[c], v) for c, v in enumerate(o)]
    if up is not None:
        o = _pw(k, s, o, 'up.weight', 'up.bias', NC, relu=False)
    act_st_vec(k, s, dst, i, o)


def pc_l1(k, s):
    _setup(k, s)
    _block(k, s, 'h0', 'h1', 'l1', QW, QH, NC, NC, 1)


def pc_pool(k, s):
    _setup(k, s)
    i, x, y = _reset_gate(k, EW, EH)
    taps = [k.op('add', k.op('mul', k.op('add', k.op('shl', y, 1), dy), QW), k.op('add', k.op('shl', x, 1), dx))
            for dy in (0, 1) for dx in (0, 1)]
    dh, de = _vdesc(k, s, 'h1'), _vdesc(k, s, 'e0')
    for g in range(NC // 4):
        tv = [_ld4h(k, dh, k.op('shl', k.op('add', t, g * QN), 3)) for t in taps]
        out = [k.fm(k.fa(k.fa(k.fa(tv[0][c], tv[1][c]), tv[2][c]), tv[3][c]), f(.25)) for c in range(4)]
        _st4h(k, de, k.op('shl', k.op('add', i, g * EN), 3), out)


def pc_d1(k, s):
    _setup(k, s)
    _block(k, s, 'e0', 'e1', 'd1', EW, EH, NC, 16, 1)


def pc_d2(k, s):
    _setup(k, s)
    _block(k, s, 'e1', 'e2', 'd2', EW, EH, 16, 16, 2, residual=True)


def pc_d3(k, s):
    _setup(k, s)
    _block(k, s, 'e2', 'u', 'd3', EW, EH, 16, 16, 4, residual=True, up=True)


def pc_l5a(k, s):
    """g = relu(h1 + bilinear x2 of u) (F.interpolate align_corners False, eighth -> quarter)"""
    _setup(k, s)
    i, x, y = _reset_gate(k, QW, QH)
    # even x: (x/2 - 1, x/2) at .75; odd: (x/2, x/2 + 1) at .25 (clamped = PyTorch's src >= 0 and i1 <= n - 1)
    ex, ey = k.op('lshr', x, 1), k.op('lshr', y, 1)
    oddx, oddy = k.compare('ne', k.op('and', x, 1), 0), k.compare('ne', k.op('and', y, 1), 0)
    x0 = k.sel(oddx, ex, k.op('sub', ex, 1), 'i32')
    y0 = k.sel(oddy, ey, k.op('sub', ey, 1), 'i32')
    fx = k.sel(oddx, f(.25), f(.75))
    fy = k.sel(oddy, f(.25), f(.75))
    gx, gy = k.fs(f(1), fx), k.fs(f(1), fy)
    cells = [_cell(k, x0, y0, dx, dy, EW, EH) for dy in (0, 1) for dx in (0, 1)]
    du, dh = _vdesc(k, s, 'u'), _vdesc(k, s, 'h1')
    for g in range(NC // 4):
        uv = [_ld4h(k, du, k.op('shl', k.op('add', n, g * EN), 3)) for n in cells]
        ho = k.op('shl', k.op('add', i, g * QN), 3)
        hv = _ld4h(k, dh, ho)
        out = []
        for c in range(4):
            up = k.fa(k.fm(gy, k.fa(k.fm(gx, uv[0][c]), k.fm(fx, uv[1][c]))),
                      k.fm(fy, k.fa(k.fm(gx, uv[2][c]), k.fm(fx, uv[3][c]))))
            out.append(_relu(k, k.fa(hv[c], up)))
        _st4h(k, dh, ho, out)


def pc_l5(k, s):
    _setup(k, s)
    i, x, y = _reset_gate(k, QW, QH)
    d = _dw(k, s, 'h1', NC, x, y, QW, QH, 1, 'l5')
    o = _pw(k, s, d, 'l5.pw.weight', 'l5.pw.bias', NC)
    L = _pw(k, s, o, 'head.weight', 'head.bias', NC, relu=False)
    off = k.op('shl', i, 3)
    for t in range(3):
        dsc = _vdesc(k, s, f'lg{t}')
        _st4h(k, dsc, off, [k.fm(L[4 * t + c], f(LOG2E)) for c in range(4)])


# candidate of each of the 12 net channels (nofull: SA1 = SA, SB1 = SB)
CAND12 = ('WB1', 'WB2', 'WAB1', 'WAB2', 'WA1', 'A0', 'B0', 'SA', 'SB', 'SA', 'SB', 'SAA')


def pc_out(k, s):
    scale = _setup(k, s, vel=True)
    _, x, y = k.init(FW, FH)
    reset = k.read('reset_flag', 0)
    paused = k.compare('une', reset, f(0), 'float')
    k.e(f'  br i1 {paused},label %copy,label %infer')
    k.e('copy:')
    k.tstore('mid', x, y, k.tex('b', x, y))
    k.e('  br label %exit')
    k.e('infer:')
    X, Y = k.cf(x), k.cf(y)
    cell = k.op('add', k.op('mul', k.op('lshr', y, 2), QW), k.op('lshr', x, 2))
    vA = _vprev(k, s, cell, scale)
    u = k.fm(k.fa(X, f(.5)), f(1 / FW))
    v = k.fm(k.fa(Y, f(.5)), f(1 / FH))
    L = []
    for t in range(3):
        c = _img_sample(k, k.desc(s['ptable'] + 32 * (t + 1), 8), u, v)
        L += [k.channel(c, j) for j in range(4)]
    # runtime candidate mask (ptable flags.y, gmv_flags 5th field): bit 0 drops the unwarped A0 / B0, bit 1 WA1
    pm = k.v(f'extractelement <4 x i32> {k.desc(s["ptable"])},i32 1')
    off_s = k.compare('ne', k.op('and', pm, 1), 0)
    off_a = k.compare('ne', k.op('and', pm, 2), 0)
    for j, off in ((5, off_s), (6, off_s), (4, off_a)):
        L[j] = k.sel(off, f(-1000), L[j])
    m = L[0]
    for l_ in L[1:]:
        m = _mx(k, m, l_)
    w = [k.fn('exp2', k.fs(l_, m)) for l_ in L]          # logits stored x log2(e) (pc_l5)
    tot = w[0]
    for w_ in w[1:]:
        tot = k.fa(tot, w_)
    wn = {}
    for wk, n in zip(w, CAND12):
        wn[n] = wk if n not in wn else k.fa(wn[n], wk)
    acc = [None] * 3
    b0 = {}
    g = geometry(k, s, x, y, X, Y, vA, scale)
    cf = None
    if HUDFIX:
        # source validity, before the stream (the test constants die before the 10 colour samples): a warped
        # candidate whose sample point lies in the hud file gets weight 0, x the stationary-source keep of its side
        # (A.3); the dropped weight goes to rem. Nothing dropped: the same weights bit for bit (select of the
        # original value) and rem = 0 exactly (tot - 0 = tot)
        from emit import TEXTURES
        cf = _img_sample(k, k.desc(TEXTURES['corrected'], 8), k.fa(k.fm(X, f(1 / FW)), f(.5 / FW)),
                         k.fa(k.fm(Y, f(1 / FH)), f(.5 / FH)))
        pts = dict(WB1=g['q1'], WB2=g['q2'], WAB1=g['b1'], WAB2=g['b2'], WA1=g['a1'],
                   SA=(k.fa(X, k.fm(k.channel(cf, 0), f(4))), k.fa(Y, k.fm(k.channel(cf, 1), f(4)))),
                   SB=(k.fs(X, k.fm(k.channel(cf, 0), f(4))), k.fs(Y, k.fm(k.channel(cf, 1), f(4)))),
                   SAA=(k.fs(X, k.fm(k.channel(cf, 2), f(4))), k.fs(Y, k.fm(k.channel(cf, 3), f(4)))))
        names = [n for n in STREAM if n in pts]
        if HUDFIX_KEEP:
            keep = _stationary_keep(k, s, X, Y, g)
            rem = None
            for n in names:
                kept = k.fm(wn[n], keep[_side(n)])
                d = k.fs(wn[n], kept)
                rem = d if rem is None else k.fa(rem, d)
                wn[n] = kept
            tot = k.fs(tot, rem)
        tot = _hud_drop(k, s, pts, names, wn, tot)
    from emit import subfix_source_drop, subfix_dest_core, _sf_mad3, _sf_max
    g2_sf = k.v(f'extractelement <4 x i32> {k.desc(s["gtable"] + 128)},i32 0')
    subfix = k.compare('ne', k.op('and', g2_sf, 256), 0)
    b1x, b1y = g['b1']
    q1x, q1y = g['q1']
    shA = k.clampf(k.fm(k.fs(_sf_max(k, k.fn('fabs', k.fs(b1x, X)), k.fn('fabs', k.fs(b1y, Y))), f(2)), f(.5)), 0, 1)
    shB = k.clampf(k.fm(k.fs(_sf_max(k, k.fn('fabs', k.fs(q1x, X)), k.fn('fabs', k.fs(q1y, Y))), f(2)), f(.5)), 0, 1)
    sf_mov = _sf_max(k, shA, shB)
    sf_active = k.op('and', subfix, k.compare('ogt', sf_mov, f(0), 'float'), 'i1')
    sf_in_lbl = f'hj{k.blocks}' if HUDFIX else 'infer'
    k.e(f'  br i1 {sf_active},label %sf_pc,label %sf_pc_done')
    k.e('sf_pc:')
    c_a1 = _rgb(k, 'a', b1x, b1y)
    c_b1 = _rgb(k, 'b', q1x, q1y)
    dab_pc = _sf_mad3(k, c_a1, c_b1)
    run_sfc = k.compare('ogt', dab_pc, f(.025), 'float')
    k.e(f'  br i1 {run_sfc},label %sf_pc_conf,label %sf_pc_done')
    k.e('sf_pc_conf:')
    au_pc = k.fm(k.fa(b1x, f(.5)), f(1 / FW))
    av_pc = k.fm(k.fa(b1y, f(.5)), f(1 / FH))
    bu_pc = k.fm(k.fa(q1x, f(.5)), f(1 / FW))
    bv_pc = k.fm(k.fa(q1y, f(.5)), f(1 / FH))
    wa_sum = wn['WAB1']
    for n_a in ('WAB2', 'WA1', 'SA', 'SAA'):
        wa_sum = k.fa(wa_sum, wn[n_a])
    wb_sum = k.fa(k.fa(wn['WB1'], wn['WB2']), wn['SB'])
    inv_ws = k.fn('amdgcn.rcp', _sf_max(k, k.fa(wa_sum, wb_sum), f(1e-4)))
    cf0_pc = k.channel(cf, 0)
    cf1_pc = k.channel(cf, 1)
    da_pc, db_pc, sm_pc = subfix_source_drop(
        k, s, cf0_pc, cf1_pc, au_pc, av_pc, bu_pc, bv_pc, c_a1, c_b1, dab_pc, shA, shB,
        k.fm(wa_sum, inv_ws), k.fm(wb_sum, inv_ws), has_hist=True, has_box4=False,
        rgb_fn=lambda side, su, sv: _rgb_uv(k, side, su, sv),
    )
    a0_sf = _rgb_at(k, 'a', x, y)
    b0_sf = _rgb_at(k, 'b', x, y)
    d0_sf = _sf_mad3(k, a0_sf, b0_sf)
    any_dr = _sf_max(k, da_pc, db_pc)
    tr_ab = k.fm(k.fm(any_dr, k.clampf(k.fm(k.fs(d0_sf, f(.045)), f(1 / .040)), 0, 1)), sm_pc)
    fl_wab = k.fm(f(.05), k.fm(db_pc, k.fs(f(1), da_pc)))
    fl_wb = k.fm(f(.05), k.fm(da_pc, k.fs(f(1), db_pc)))
    wn_sf = {}
    rem_sf = None
    for n_k in STREAM:
        if n_k in ('A0', 'B0'):
            dr_k = tr_ab
        elif n_k in B_SIDE:
            dr_k = db_pc
        else:
            dr_k = da_pc
        kept_k = k.fm(wn[n_k], k.fs(f(1), dr_k))
        if n_k == 'WAB1':
            kept_k = _sf_max(k, kept_k, fl_wab)
        elif n_k == 'WB1':
            kept_k = _sf_max(k, kept_k, fl_wb)
        d_k = k.fs(wn[n_k], kept_k)
        rem_sf = d_k if rem_sf is None else k.fa(rem_sf, d_k)
        wn_sf[n_k] = kept_k
    tot_sf = k.fs(tot, rem_sf)
    k.e('  br label %sf_pc_done')
    k.e('sf_pc_done:')
    for n_k in STREAM:
        wn[n_k] = k.v(f'phi float [{wn[n_k]},%{sf_in_lbl}],[{wn[n_k]},%sf_pc],[{wn_sf[n_k]},%sf_pc_conf]')
    tot = k.v(f'phi float [{tot},%{sf_in_lbl}],[{tot},%sf_pc],[{tot_sf},%sf_pc_conf]')

    a0_tmp = {}
    d0_st = {}

    def sink(n, c):
        if n == 'A0':
            a0_tmp['c'] = c
        elif n == 'B0':
            b0['c'] = c
            d0_st['v'] = _sf_mad3(k, a0_tmp['c'], c)
        for j in range(3):
            t = k.fm(wn[n], c[j])
            acc[j] = t if acc[j] is None else k.fa(acc[j], t)
    stream(k, s, x, y, X, Y, g, sink, cf)
    inv = k.fn('amdgcn.rcp', tot)
    # guard: a non-finite blend (NaN / inf logits) shows B(p) instead of black (never taken on the CPU checks).
    # HUDFIX: the kept weight must reach .02 of the top candidate's (exp2(0) = 1, so the full sum is >= 1 and the
    # test is the old tot > 0 whenever nothing was dropped); less = every source was invalid -> B(p)
    good = k.op('and', k.compare('ogt', tot, f(.02 if HUDFIX else 0), 'float'),
                k.compare('olt', tot, f(INF), 'float'), 'i1')
    # hud file (gtable dword 3, v2.36 packing as gmv.hud236): inside the rectangle / circle B(p), as the gather does
    # (and, as there, only with the hud236 runtime flag on).
    # The minimap turns with the camera, so A0 != B0 there and the net blends them (doubled icons) or warps it.
    use_b = k.op('or', k.op('xor', good, 'true', 'i1'), _hud_file(k, s, x, y), 'i1')
    if HUDFIX and HUDFIX_PROTECT:
        blend = _protect_dest(k, s, X, Y, [k.clampf(k.fm(v_, inv), 0, 1) for v_ in acc], b0)
        rgb = [k.sel(use_b, bq, v_) for v_, bq in zip(blend, b0['c'])]
    else:
        rgb = [k.sel(use_b, bq, k.clampf(k.fm(v_, inv), 0, 1)) for v_, bq in zip(acc, b0['c'])]
    run_dc = k.op('and', sf_active, k.op('xor', use_b, 'true', 'i1'), 'i1')
    k.e(f'  br i1 {run_dc},label %sf_pc_dest,label %sf_pc_dest_done')
    k.e('sf_pc_dest:')
    au_d = k.fm(k.fa(b1x, f(.5)), f(1 / FW))
    av_d = k.fm(k.fa(b1y, f(.5)), f(1 / FH))
    bu_d = k.fm(k.fa(q1x, f(.5)), f(1 / FW))
    bv_d = k.fm(k.fa(q1y, f(.5)), f(1 / FH))
    rgb_d, d_lbl = subfix_dest_core(k, s, u, v, k.channel(cf, 0), k.channel(cf, 1), au_d, av_d, bu_d, bv_d,
                                    rgb, d0_st['v'], b0['c'], sf_mov, 'sf_pc_dest', '_pc', has_box4=False,
                                    rgb_fn=lambda side, su, sv: _rgb_uv(k, side, su, sv))
    k.e('  br label %sf_pc_dest_done')
    k.e('sf_pc_dest_done:')
    rgb = [k.v(f'phi float [{rgb[c]},%sf_pc_done],[{rgb_d[c]},%{d_lbl}]') for c in range(3)]
    k.tstore('mid', x, y, k.vec(rgb + [f(1)]))


# HUDFIX (pc_out, c2_out): A.2 source inside the hud file -> weight 0; A.3 stationary source (protect4 trust) with a
# moving candidate -> weight x keep (tiers.tr_gather_fast ramps); B protect4.x at the destination -> still colour.
# All gated by the runtime hud236 flag (gflags2 bit 3). Off here = the kernels of b59dbf6 (header bit for bit).
HUDFIX = _os.environ.get('HUDFIX', '1') == '1'
HUDFIX_KEEP = _os.environ.get('HUDFIX_KEEP', '0') == '1'
HUDFIX_PROTECT = _os.environ.get('HUDFIX_PROTECT', '0') == '1'
B_SIDE = ('WB1', 'WB2', 'SB')


def _side(n):
    return 'b' if n in B_SIDE else 'a'


def _hud_drop(k, s, pts, names, wn, tot):
    """A.2: weight 0 for a warped candidate whose sample point lies in the hud file (gtable dword 3, 8 px units, as
    _hud_file), the dropped weight subtracted from tot. Uniform branches: no hud file or hud236 off -> nothing runs
    (weights and tot as they were); circle (4th byte 0) or rectangle -> its own test only. In doubled pixel
    coordinates e = 2 q - c2: circle c2 = 2 (x0, y0), inside |e|^2 <= (2 (r + 1))^2 (r + 1: a bilinear tap of the ring's
    last pixel counts); rectangle [x0, x1) x [y0, y1) widened by 1 px: c2 = x0 + x1 - 1, inside |e| <= x1 - x0 + 2 per
    axis. Per candidate 2 v_mad + (circle) 2 + 1 compare / (rectangle) 2 compares + select, sub, add. Updates wn in
    place, returns the new tot."""
    hudw = k.v(f'extractelement <4 x i32> {k.desc(s["gtable"])},i32 3')
    g2 = k.v(f'extractelement <4 x i32> {k.desc(s["gtable"] + 128)},i32 0')
    live = k.op('and', k.compare('ne', k.op('and', g2, 8), 0), k.compare('ne', hudw, 0), 'i1')
    hb = [k.op('shl', k.op('and', k.op('lshr', hudw, 8 * j), 255), 3) for j in range(4)]
    circ = k.compare('eq', hb[3], 0)
    fl = lambda v: k.cast('sitofp', v, 'i32', 'float')  # noqa: E731
    k.blocks = getattr(k, 'blocks', 0) + 1
    n_ = k.blocks
    lc = k.op('and', live, circ, 'i1')
    lr = k.op('and', live, k.op('xor', circ, 'true', 'i1'), 'i1')
    k.e(f'  br i1 {lc},label %hc{n_},label %hq{n_}')
    k.e(f'hq{n_}:')
    k.e(f'  br i1 {lr},label %hr{n_},label %hj{n_}')
    outs = {}
    for lab in ('hc', 'hr'):
        k.e(f'{lab}{n_}:')
        if lab == 'hc':
            cx, cy = fl(k.op('shl', hb[0], 1)), fl(k.op('shl', hb[1], 1))
            d1 = k.op('shl', k.op('add', hb[2], 1), 1)
            r2 = fl(k.op('mul', d1, d1))
        else:
            cx = fl(k.op('add', hb[0], k.op('sub', hb[2], 1)))
            cy = fl(k.op('add', hb[1], k.op('sub', hb[3], 1)))
            hx = fl(k.op('add', k.op('sub', hb[2], hb[0]), 2))
            hy = fl(k.op('add', k.op('sub', hb[3], hb[1]), 2))
        rem = None
        ws = {}
        for n in names:
            q = pts[n]
            ex = k.fs(k.fm(q[0], f(2)), cx)
            ey = k.fs(k.fm(q[1], f(2)), cy)
            if lab == 'hc':
                bad = k.compare('ole', k.fa(k.fm(ex, ex), k.fm(ey, ey)), r2, 'float')
            else:
                bad = k.op('and', k.compare('ole', k.fn('fabs', ex), hx, 'float'),
                           k.compare('ole', k.fn('fabs', ey), hy, 'float'), 'i1')
            ws[n] = k.sel(bad, f(0), wn[n])
            d = k.fs(wn[n], ws[n])
            rem = d if rem is None else k.fa(rem, d)
        outs[lab] = (ws, k.fs(tot, rem))
        k.e(f'  br label %hj{n_}')
    k.e(f'hj{n_}:')
    for n in names:
        wn[n] = k.v(f'phi float [{wn[n]},%hq{n_}],[{outs["hc"][0][n]},%hc{n_}],[{outs["hr"][0][n]},%hr{n_}]')
    return k.v(f'phi float [{tot},%hq{n_}],[{outs["hc"][1]},%hc{n_}],[{outs["hr"][1]},%hr{n_}]')


def _stationary_keep(k, s, X, Y, g):
    """per side the tr_gather_fast keep(): 1 - trust x shift, trust = sat((protect4.y at the side's sample point - .6)
    / .4) (one read: q1 for the B side, a1 for the A side), shift = sat((max |q - p| / 4 cells - .8) / .65); x 0 with
    hud236 off (keep = 1 exactly)"""
    out = {}
    for side, q in (('b', g['q1']), ('a', g['a1'])):
        u = k.fm(k.fa(q[0], f(.5)), f(1 / FW))
        v = k.fm(k.fa(q[1], f(.5)), f(1 / FH))
        t = k.channel(k.tex('hud', u, v, True, 3), 1)
        trust = k.clampf(k.fm(k.fs(t, f(.60)), f(1 / .40)), 0, 1)
        ext = _mx(k, k.fn('fabs', k.fs(q[0], X)), k.fn('fabs', k.fs(q[1], Y)))
        shift = k.clampf(k.fm(k.fs(ext, f(3.2)), f(1 / 2.6)), 0, 1)
        g2 = k.v(f'extractelement <4 x i32> {k.desc(s["gtable"] + 128)},i32 0')
        out[side] = k.fs(f(1), k.fm(k.sel(k.compare('ne', k.op('and', g2, 8), 0), trust, f(0)), shift))
    return out


def _protect_dest(k, s, X, Y, blend, b0):
    """protect4.x at the destination: lerp to the still colour B(p) (the hud file's colour; tr_gather_fast takes
    (A + B) / 2, which costs 3 more VGPRs over the stream here). Exactly blend where protect is 0 or hud236 off."""
    u = k.fm(k.fa(X, f(.5)), f(1 / FW))
    v = k.fm(k.fa(Y, f(.5)), f(1 / FH))
    g2 = k.v(f'extractelement <4 x i32> {k.desc(s["gtable"] + 128)},i32 0')
    p = k.sel(k.compare('ne', k.op('and', g2, 8), 0), k.channel(k.tex('hud', u, v, True, 1), 0), f(0))
    return [k.sel(k.compare('ogt', p, f(0), 'float'), k.lerp(c, bq, p), c) for c, bq in zip(blend, b0['c'])]


def _hud_file(k, s, x, y):
    """pixel (x, y) inside the hud file's rectangle (x0 y0 x1 y1) or circle (cx cy r, 4th byte 0), 8 px units; 0 = no
    file (hud_protect 0 or none on the console) -> false. Gated like gmv.hud236 by the runtime hud236 flag (gflags2
    bit 3 = 3rd field of /data/bb_probe/gmv_flags, default on): 0 -> false (pc_out as 16a833f)"""
    hudw = k.v(f'extractelement <4 x i32> {k.desc(s["gtable"])},i32 3')
    g2 = k.v(f'extractelement <4 x i32> {k.desc(s["gtable"] + 128)},i32 0')
    on = k.compare('ne', k.op('and', g2, 8), 0)
    hb = [k.op('and', k.op('lshr', hudw, 8 * j), 255) for j in range(4)]
    hx0, hy0, hx1, hy1 = [k.op('shl', v, 3) for v in hb]
    inx = k.op('and', k.compare('uge', x, hx0), k.compare('ult', x, hx1), 'i1')
    iny = k.op('and', k.compare('uge', y, hy0), k.compare('ult', y, hy1), 'i1')
    cdx, cdy = k.op('sub', x, hx0), k.op('sub', y, hy0)
    cin = k.compare('ule', k.op('add', k.op('mul', cdx, cdx), k.op('mul', cdy, cdy)), k.op('mul', hx1, hx1))
    inside = k.v(f'select i1 {k.compare("eq", hy1, 0)},i1 {cin},i1 {k.op("and", inx, iny, "i1")}')
    return k.op('and', k.op('and', inside, k.compare('ne', hudw, 0), 'i1'), on, 'i1')


def pc_vcopy(k, s):
    """vprev = B's vector at the cell centre, cleaned (NaN / +-inf -> 0, clamp +-1024) and scaled, FP16 (exact for the FP16
    game texel at scale 1): A's vector next frame. gv_wide (F4): the decoded vector (_vel), as gmv_splat_w's D x 4"""
    scale = _setup(k, s, vel=True)
    i, x, y = k.init(QW, QH)
    # F1q: the nearest depth sample of B's cell (A's next frame), else (2, 2); with a zidx buffer the index gmv_splat
    # (_w) stored this frame (same texels, same rule) instead of 4 more depth reads
    ox, oy = f1q_sample(k, s, i, x, y, 'load' if s.get('zidx') else 'compute')
    vx, vy = _vel(k, s, k.op('add', k.op('shl', x, 2), ox), k.op('add', k.op('shl', y, 2), oy), scale)
    d = _vdesc(k, s, 'vprev')
    b = k.op('shl', i, 2)
    _sth(k, d, b, vx)
    _sth(k, d, k.op('add', b, 2), vy)


EMITTERS = {n: globals()[n] for n in PASSES}
hudfix_uses()
