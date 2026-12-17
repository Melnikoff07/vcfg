"""m2q on the console's inputs: A's own vector and depth only on the quarter grid (variant 'vq').

The console has no full-resolution copy of the previous frame's game vectors or depth (pool budget, see
classic/canvas/pcnet.py). What it keeps of frame A:
  vAq (2, 270, 480): A's 33 ms game vector at the cell centres (4x + 2, 4y + 2), the raw FP16 texel (pc_vcopy)
  zAn (270, 480):    A's near depth of the cell (depth_near: max of 4 reverse-Z samples, FP16; the gmv 'depth_a')
Every m2q input that used A's full-resolution vector / depth is redefined on them (everything else is m2q):
  vA(p)  -> vAq of the cell of p (nearest-cell upsample)          used by WA1, a1 and the vA features
  zA(q)  -> zAn of the cell of the pixel nearest to q              used by zAb1, zAb2, zAa1 (and the unused zA channel)
pool4 of the nearest-cell vA is vAq itself, so the quarter features see exactly the stored values.
Code: E:/ngfg/work/pcnet (read only) core.py / model.py; this module only replaces core.candidates."""
import sys
import torch
import torch.nn.functional as F

PCNET = 'E:/ngfg/work/pcnet'
if PCNET not in sys.path:
    sys.path.insert(0, PCNET)
import core as C        # noqa: E402


# variant: 'vq' = A's per-pixel vector for WA1 / a1 = the cell's (nearest), 'vq2' = bilinear between the cell centres
# (F.interpolate align_corners False). The quarter features use the cell values in both.
VARIANT = 'vq'


def up_bilinear(a):
    """(c, h, w) -> (c, 4h, 4w), F.interpolate bilinear align_corners False"""
    return F.interpolate(a[None], scale_factor=4, mode='bilinear', align_corners=False)[0]


def up4(a):
    """nearest-cell upsample (..., h, w) -> (..., 4h, 4w)"""
    return a.repeat_interleave(4, -1).repeat_interleave(4, -2)


def quarter_a(t):
    vAq = t['vA'][:, 2::4, 2::4].half().float()          # the stored FP16 texel (vA is FP16-exact on the console)
    zAn = C.near_cells(t['zA'])                           # FP16 near depth of the cell, [0, 1]
    return vAq, zAn


def candidates(t, variant=None):
    """core.candidates with A's vector / depth from the quarter grid (see the module doc); variant None = VARIANT"""
    x, y = C.grid()
    A, B, vB = t['A'], t['B'], t['vB']
    vAq, zAn = quarter_a(t)
    vA = up4(vAq)
    zB, zA = t['zB'][None], up4(zAn)[None]
    q1x, q1y = x - .5 * vB[0], y - .5 * vB[1]
    v1 = C.fetch(vB, q1x, q1y, 'nearest')
    q2x, q2y = x - .5 * v1[0], y - .5 * v1[1]
    v2 = C.fetch(vB, q2x, q2y, 'nearest')
    b1x, b1y = q1x + v1[0], q1y + v1[1]
    b2x, b2y = q2x + v2[0], q2y + v2[1]
    va = up_bilinear(vAq) if (variant or VARIANT) == 'vq2' else vA
    a1x, a1y = x + .5 * va[0], y + .5 * va[1]
    c = torch.cat((C.fetch(B, q1x, q1y), C.fetch(B, q2x, q2y), C.fetch(A, b1x, b1y), C.fetch(A, b2x, b2y),
                   C.fetch(A, a1x, a1y), A, B), 0)
    zs = torch.cat((zB, zA, C.fetch(zB, q1x, q1y, 'nearest'), C.fetch(zB, q2x, q2y, 'nearest'),
                    C.fetch(zA, b1x, b1y, 'nearest'), C.fetch(zA, b2x, b2y, 'nearest'),
                    C.fetch(zA, a1x, a1y, 'nearest')), 0)
    return c, C.lz(zs), vA


def hud_b(out, B, cx=C.HUD_C[0], cy=C.HUD_C[1], r=C.HUD_R):
    """pc_out with the console's hud file (circle cx cy r, 8 px units): B(p) inside the circle"""
    x, y = C.grid(*out.shape[-2:])
    return torch.where(((x - cx) ** 2 + (y - cy) ** 2 <= r * r)[None], B, out)


def q8(x):
    return (x.clamp(0, 1) * 255 + .5).floor() / 255


class rint_nearest:
    """context: core.fetch 'nearest' = round half to even of the clamped pixel coordinate (the shaders' rule) instead
    of grid_sample's normalise / unnormalise round trip (which can flip exact .5 ties)"""
    def __enter__(self):
        self.orig = C.fetch

        def fetch(img, X, Y, mode='bilinear'):
            if mode != 'nearest':
                return self.orig(img, X, Y, mode)
            h, w = img.shape[-2:]
            return img[:, torch.round(Y.clamp(0, h - 1)).long(), torch.round(X.clamp(0, w - 1)).long()]
        C.fetch = fetch
        return self

    def __exit__(self, *a):
        C.fetch = self.orig


def all_inputs(t, variant=None):
    """the net's inputs as evaluate.py feeds m2q (8-bit candidates / holes, float f), vq definitions:
    c (36, H, W), f (11, H, W), holes (3, H, W) in the m2q (nofull) layout. A's splat (SAA, hole A) uses A's cell
    vectors in FP16 as the console stores them (the training cache2 had them in FP32: < 1e-3 relative)"""
    c, z, vA = candidates(t, variant)
    sc, holes = C.splat_cands(dict(t, vA=t['vA'].half().float()), full=False)
    c, sc, holes = q8(c), q8(sc), q8(holes)
    # nofull: SA1 / SB1 = SA / SB, hole flags (q, q, a); splat_cands(full=False) already duplicates them
    cc = torch.cat((c, sc), 0)
    f = torch.cat((t['vB'], vA, z), 0)
    return cc, f, holes


# ------------------------------------------------------------------ vq2 features: half of each cell's pixels
import model as M          # noqa: E402


def cb_mask(h, w, dev):
    """checkerboard (x + y) even, in frame (or 4-aligned crop) coordinates"""
    y, x = torch.meshgrid(torch.arange(h, device=dev), torch.arange(w, device=dev), indexing='ij')
    return ((x + y) % 2 == 0).float()


def pool4cb(x):
    """mean over the 8 checkerboard pixels of each 4x4 cell (the shader samples only those)"""
    m = cb_mask(x.shape[-2], x.shape[-1], x.device)
    return F.avg_pool2d(x * m, 4) * 2


def qfeat2_cb(c, f, holes):
    """model.qfeat2 (nofull layout) with every per-pixel term pooled over the checkerboard pixels only; the vector
    features (pool4 of vB / vA, their neighbour spreads) and the depth jump stay on all 16 pixels"""
    cand = M.cand
    d = lambda i, j: pool4cb((cand(c, i) - cand(c, j)).abs().mean(1, keepdim=True)) * 4  # noqa: E731
    base = pool4cb(cand(c, M.I_WB1)) - .5
    diffs = [d(k, M.I_WB1) for k in range(1, M.NC2)]
    pairs = [d(M.I_WB2, M.I_WAB2), d(M.I_WA1, M.I_WAB1), d(M.I_A0, M.I_B0), d(M.I_SA, M.I_SB), d(M.I_SA1, M.I_SB1),
             d(M.I_SAA, M.I_SB)]
    pool4 = M.pool4
    vB, vA = pool4(f[:, 0:2]), pool4(f[:, 2:4])
    vec = [(vB / 32).clamp(-4, 4), (vA / 32).clamp(-4, 4), ((vB - vA).norm(dim=1, keepdim=True) / 16).clamp(0, 4),
           (M.nbr_dis(vB) / 8).clamp(0, 4), (M.nbr_dis(vA) / 8).clamp(0, 4)]
    z = f[:, 4:11]
    zB, zBq1, zBq2, zAb1, zAb2, zAa1 = z[:, 0:1], z[:, 2:3], z[:, 3:4], z[:, 4:5], z[:, 5:6], z[:, 6:7]
    zc = F.max_pool2d(zB, 4)
    jump = ((F.max_pool2d(zc, 3, 1, 1) + F.max_pool2d(-zc, 3, 1, 1)) / 4).clamp(0, 2)
    zr = M.zrel
    dep = [jump, pool4cb(zr(zBq1, zAb1)), pool4cb(zr(zBq2, zAb2)), pool4cb(zr(zBq1, zAa1)), pool4cb(zr(zBq1, zBq2)),
           pool4cb((zBq1 < -29).float()), pool4cb((zAb1 < -29).float()), pool4cb((zAa1 < -29).float())]
    return torch.cat([base] + diffs + pairs + [pool4cb(holes)] + vec + dep, 1)


class NetCB(M.Net2):
    """Net2 (no refine) on qfeat2_cb"""
    def forward(self, c, f, holes):
        lg = self.core(qfeat2_cb(c, f, holes))
        L = F.interpolate(lg, size=c.shape[-2:], mode='bilinear', align_corners=False)
        for j in getattr(self, 'drop', ()):        # the runtime candidate mask (pc_out): channel off
            L[:, j] = -1000
        w = torch.softmax(L, 1)
        out = sum(w[:, k:k + 1] * M.cand(c, k) for k in range(M.NC2))
        return out, w


def load_net(run):
    """pcnet evaluate.load_net, NetCB for the vq2 runs; net.variant = the inputs it was trained on (pass it to
    all_inputs: a vq2 net fed the 'vq' inputs gets WA1 from the nearest cell)"""
    import evaluate as E
    d = torch.load(f'{run}/net.pt', weights_only=False)
    a = d['args']
    if a.get('variant') != 'vq2':
        net = E.load_net(run)
        net.variant = a.get('variant', 'vq')
        return net
    net = (NetCBZ if a.get('zfeat') else NetCB)(a['c'], a['ce'], a['rh'], False).to(C.DEV)
    net.load_state_dict(d['state']); net.eval()
    net.v2, net.nofull = True, True
    net.variant = 'vq2'
    return net


# ------------------------------------------------------------------ vq2z: + game depth relative to the local near layer
NZ = 7


def zfeat_cb(f):
    """7 quarter features: depth of each candidate's source relative to the local near layer zN (max over the 3x3 cells
    of the cell max lz(zB), the pc_nbr window), zrel (log2 ratio / 2, clamped +-2: format-free, 0 = on the near layer,
    < 0 = behind it): zBq1, zBq2, zAb1, zAb2, zAa1 per pixel pooled over the checkerboard pixels, and per cell the cell's
    own B near (max lz(zB)) and A near (zAn) against zN"""
    z = f[:, 4:11]
    zc = F.max_pool2d(z[:, 0:1], 4)
    zN = F.max_pool2d(zc, 3, 1, 1)
    zNu = up4(zN)
    zr = M.zrel
    pix = [pool4cb(zr(z[:, j:j + 1], zNu)) for j in (2, 3, 4, 5, 6)]
    zAc = F.max_pool2d(z[:, 1:2], 4)
    return torch.cat(pix + [zr(zc, zN), zr(zAc, zN)], 1)


class NetCBZ(NetCB):
    """NetCB with zfeat_cb appended to the l0 input (38 + 7)"""
    def __init__(self, *a):
        super().__init__(*a)
        self.l0 = torch.nn.Conv2d(M.NQ2 + NZ, self.c, 1)

    def forward(self, c, f, holes):
        lg = self.core(torch.cat((qfeat2_cb(c, f, holes), zfeat_cb(f)), 1))
        L = F.interpolate(lg, size=c.shape[-2:], mode='bilinear', align_corners=False)
        for j in getattr(self, 'drop', ()):
            L[:, j] = -1000
        w = torch.softmax(L, 1)
        out = sum(w[:, k:k + 1] * M.cand(c, k) for k in range(M.NC2))
        return out, w
