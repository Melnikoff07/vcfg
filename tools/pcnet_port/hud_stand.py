"""HUDFIX stand: the generated pcnet kernels on the CPU (shader_check.Kernels) on a synthetic camera pan.

Scene: bright sky (top) over a textured ground, panned horizontally (and optionally vertically) by D px per game frame
(30 fps game: A -> B = D, so the true middle frame is the scene shifted by D / 2). Game vectors vB = vA = D everywhere
(also under the HUD, as games write the world's vector there). Two static overlays at the same screen place in A and B:
  disc: the minimap (ring + inner pattern) under the console's hud-file circle 216 904 112 (shader_check.HUD_PACKED)
  text: a bright subtitle line at y 960..990, x 700..1220, NOT covered by any hud file
Optional protect4 (T# 'hud', 480 x 270, pitch 512): what hud_anchor would write for these overlays (--protect): channel 0
protect = 1 on the overlay cells, channel 1 trust (stationary) = 1 on the overlay cells, 2 / 3 = 0.

Prints per case: ghost = max / p99 |mid - G| (x 255) in a band 4..64 px around the disc (outside the hud circle) and
around the text (outside the text box), edge = mean luminance (x 255) of mid - G in the 64 px bands on each side,
plus the width of the band where |mean column error| > 2/255.
Usage: hud_stand.py GEN_DIR WORK_DIR [--d 0,30,60,100,150] [--dy 0] [--gflags 12] [--protect] [--save DIR]"""
import sys
import os
from pathlib import Path
import numpy as np

HERE = Path(__file__).resolve().parent
import shader_check as S       # noqa: E402

FH, FW, QH, QW = 1080, 1920, 270, 480
HUD_C, HUD_R = (216, 904), 112
# HUD_FILE="cx cy r" (8 px units): the hud-file circle the kernels get (default the console's 27 113 14 = 216 904 112).
# The PC captures place the minimap at about (168, 904): HUD_FILE="21 113 14" for them.
if os.environ.get('HUD_FILE'):
    _h = [int(v) for v in os.environ['HUD_FILE'].split()]
    HUD_C, HUD_R = (8 * _h[0], 8 * _h[1]), 8 * _h[2]
    S.HUD_PACKED = _h[0] | _h[1] << 8 | _h[2] << 16
TEXT = (960, 990, 700, 1220)     # y0 y1 x0 x1
TID_HUD = 12


def scene(h, w, seed=3):
    rng = np.random.default_rng(seed)
    y = np.arange(h, dtype=np.float32)[:, None]
    x = np.arange(w, dtype=np.float32)[None, :]
    sky = np.stack([.70 + .15 * (1 - y / h) + 0 * x, .80 + .12 * (1 - y / h) + 0 * x, .92 + 0 * x + 0 * y], 2)
    # clouds: smooth bright blobs
    for _ in range(60):
        cx, cy, r = rng.uniform(0, w), rng.uniform(0, h * .45), rng.uniform(20, 90)
        g = np.exp(-(((x - cx) ** 2 + ((y - cy) * 2) ** 2) / (2 * r * r)))[..., None]
        sky = sky + .08 * g
    # ground: textured, mid-dark, from 55 % of the height
    tex = np.zeros((h, w), np.float32)
    for s in (3, 7, 17, 41):
        n = rng.random((h // s + 2, w // s + 2)).astype(np.float32)
        tex += np.kron(n, np.ones((s, s), np.float32))[:h, :w] / 4
    ground = np.stack([.25 + .35 * tex, .30 + .30 * tex, .15 + .25 * tex], 2)
    # vertical posts every ~97 px (strong verticals: shows a horizontal shift)
    posts = ((x.astype(int) % 97) < 6)[..., None] * np.ones((h, 1, 1), bool)
    img = np.where((y < h * .55)[..., None], sky, ground)
    img = np.where(posts & (y > h * .3)[..., None], np.array([.12, .10, .08], np.float32), img)
    return np.clip(img, 0, 1).astype(np.float32)


def overlays():
    """(rgb (FH, FW, 3), alpha (FH, FW)) of the static HUD: minimap disc + subtitle line"""
    y, x = np.mgrid[0:FH, 0:FW].astype(np.float32)
    rgb = np.zeros((FH, FW, 3), np.float32)
    al = np.zeros((FH, FW), np.float32)
    r = np.hypot(x - HUD_C[0], y - HUD_C[1])
    disc = r <= 100
    rgb[disc] = [.10, .12, .10]
    ring = (r > 92) & (r <= 100)
    rgb[ring] = [.95, .95, .90]
    icons = disc & ((((x - HUD_C[0]) // 12 + (y - HUD_C[1]) // 12) % 3) == 0) & (r < 80)
    rgb[icons] = [.95, .80, .20]
    al[disc] = 1
    y0, y1, x0, x1 = TEXT
    box = (y >= y0) & (y < y1) & (x >= x0) & (x < x1)
    glyph = box & (((x - x0) % 14 < 3) | ((y - y0) % 10 < 3)) & (((x - x0) // 70) % 5 != 4)
    rgb[glyph] = [1, 1, 1]
    al[glyph] = 1
    return rgb, al


def frames(S_, D, Dy):
    """A, B, G (true middle) as float (FH, FW, 3) from the big scene S_, camera at offset 0 / D / D/2"""
    m = 400
    def crop(o, oy):
        return S_[m + oy:m + oy + FH, m + o:m + o + FW]
    A, B = crop(0, 0), crop(D, Dy)
    G = .5 * (crop(int(np.floor(D / 2)), int(np.floor(Dy / 2))) + crop(int(np.ceil(D / 2)), int(np.ceil(Dy / 2))))
    ov, al = overlays()
    put = lambda I: I * (1 - al[..., None]) + ov * al[..., None]  # noqa: E731
    return put(A), put(B), put(G), al


def protect4(al):
    """what hud_anchor writes for the static overlays: protect / trust 1 on any cell they touch"""
    cell = al.reshape(QH, 4, QW, 4).max((1, 3)) > 0
    p = np.zeros((QH, 512, 4), np.float32)
    p[:, :QW, 0] = cell
    p[:, :QW, 1] = cell
    return p


def lum(c):
    return c[0] * .299 + c[1] * .587 + c[2] * .114


def run(gen, work, Ds, Dy, gflags, prot, save):
    S.HUD, S.GFLAGS = True, gflags
    K = S.Kernels(Path(gen), Path(work))
    from emit import TEXTURES
    big = scene(FH + 800, FW + 800)
    rows = []
    for D in Ds:
        A, B, G, al = frames(big, D, Dy)
        u8 = lambda I: (np.clip(I, 0, 1) * 255 + .5).astype(np.uint8)  # noqa: E731
        A8, B8 = u8(A), u8(B)
        vB = np.zeros((2, FH, FW), np.float32); vB[0] = D; vB[1] = Dy
        z = np.full((FH, FW), .5, np.float32)
        vAq = np.zeros((2, QH, QW), np.float16); vAq[0] = D; vAq[1] = Dy
        if prot:
            p4 = np.ascontiguousarray(protect4(al) if D or Dy else np.zeros((QH, 512, 4), np.float32))
            K.keep.append(p4)
            K.table[TEXTURES['hud'] // 4] = TID_HUD
            K.lib.rt_set_texture(TID_HUD, p4.ctypes.data, QW, QH, 512, 1)
        else:
            K.table[TEXTURES['hud'] // 4] = TID_HUD
            z4 = np.zeros((QH, 512, 4), np.float32); K.keep.append(z4)
            K.lib.rt_set_texture(TID_HUD, z4.ctypes.data, QW, QH, 512, 1)
        sh = K.frame(A8, B8, vB, z, z, vAq)
        mid = sh['mid']                                   # (3, FH, FW)
        Gq = (u8(G).astype(np.float32) / 255).transpose(2, 0, 1)
        Bq = (B8.astype(np.float32) / 255).transpose(2, 0, 1)
        err = np.abs(mid - Gq).max(0) * 255
        y, x = np.mgrid[0:FH, 0:FW]
        r = np.hypot(x - HUD_C[0], y - HUD_C[1])
        ring = (r > HUD_R + 4) & (r <= HUD_R + 64)
        ty0, ty1, tx0, tx1 = TEXT
        tb = (y >= ty0 - 64) & (y < ty1 + 64) & (x >= tx0 - 64) & (x < tx1 + 64)
        tb &= ~((y >= ty0 - 4) & (y < ty1 + 4) & (x >= tx0 - 4) & (x < tx1 + 4))
        inside_t = (y >= ty0) & (y < ty1) & (x >= tx0) & (x < tx1)
        dl = (lum(mid) - lum(Gq)) * 255                   # signed luminance error
        free = al == 0
        free &= ~(r <= HUD_R + 70) & ~((y >= ty0 - 70) & (y < ty1 + 70))
        col = np.array([dl[:, j][free[:, j]].mean() for j in range(FW)])
        rowm = np.array([dl[i][free[i]].mean() if free[i].any() else 0 for i in range(FH)])

        def width(prof, side):
            p = prof if side == 0 else prof[::-1]
            n = 0
            while n < len(p) and abs(p[n]) > 2:
                n += 1
            return n
        rr = dict(D=D, Dy=Dy, gflags=gflags, protect=prot,
                  disc_max=round(float(err[ring].max()), 1), disc_p99=round(float(np.quantile(err[ring], .99)), 1),
                  text_max=round(float(err[tb].max()), 1), text_p99=round(float(np.quantile(err[tb], .99)), 1),
                  text_in_max=round(float(err[inside_t].max()), 1),
                  hud_in_max=round(float(np.abs(mid - Bq).max(0)[r <= HUD_R].max() * 255), 1),
                  edgeL=round(float(col[:64].mean()), 2), edgeR=round(float(col[-64:].mean()), 2),
                  edgeT=round(float(rowm[:64].mean()), 2), edgeB=round(float(rowm[-64:].mean()), 2),
                  wL=width(col, 0), wR=width(col, 1), wT=width(rowm, 0), wB=width(rowm, 1),
                  centre=round(float(col[400:1500].mean()), 2),
                  lumL_mid=round(float(lum(mid)[:, :64][free[:, :64]].mean() * 255), 1),
                  lumL_G=round(float(lum(Gq)[:, :64][free[:, :64]].mean() * 255), 1),
                  lumR_mid=round(float(lum(mid)[:, -64:][free[:, -64:]].mean() * 255), 1),
                  lumR_G=round(float(lum(Gq)[:, -64:][free[:, -64:]].mean() * 255), 1))
        print(rr, flush=True)
        rows.append(rr)
        if save:
            from PIL import Image
            out = Path(save); out.mkdir(parents=True, exist_ok=True)
            m8 = (np.clip(mid.transpose(1, 2, 0), 0, 1) * 255 + .5).astype(np.uint8)
            tag = f'd{D}_dy{Dy}_g{gflags}{"_p" if prot else ""}'
            Image.fromarray(m8).save(out / f'mid_{tag}.png')
            Image.fromarray(np.concatenate([u8(G), m8], 1)[700:1080, :1600]).save(out / f'crop_{tag}.png')
            np.save(out / f'col_{tag}.npy', col)
    return rows


SNAP = os.environ.get('HUD_SNAPSHOT') == '1'
PRELUDE = ['box8', 'tiles32', 'hist32', 'cut_pause', 'hud_anchor']


def kernels(gen, work):
    """shader_check.Kernels plus the kept passes of the net order before depth_near (box8 .. hud_anchor), so protect4
    (T# 'hud') is what the console computes; the pool keeps the persistent buffers between frames (warm up with the
    earlier triplets of a burst)"""
    S.NAMES[:] = ['depth_near'] + PRELUDE + [n for n in S.NAMES if n != 'depth_near' and n not in PRELUDE]
    K = S.Kernels(Path(gen), Path(work))
    from emit import TEXTURES
    o = K.man['buffers']['protect4']['offset']
    K.table[TEXTURES['hud'] // 4] = TID_HUD
    K.lib.rt_set_texture(TID_HUD, K.pool.ctypes.data + o, QW, QH, 512, 2)     # FP16 x 4, pitch 512 (canvas_live t + 48)
    run0 = K.run

    def run(name):
        if name in PRELUDE:
            s = K.steps[name]
            assert K.lib.rt_run(K.kern[name], s['gx'], s['gy'], 1) == 0, name
            if name == 'hud_anchor':      # the net order may reuse these bytes later in the frame (place_pc)
                raw = K.view(o, '<f2', QH * 512 * 4).copy()
                K.prot = raw.reshape(QH, 512, 4)[:, :QW].astype(np.float32)
                if SNAP:                   # T# 'hud' on a copy taken here (a build whose layout does not keep protect4)
                    K.snap = raw
                    K.lib.rt_set_texture(TID_HUD, raw.ctypes.data, QW, QH, 512, 2)
            return
        run0(name)
    K.run = run
    return K


def protect_of(K):
    return K.prot


def real(gen, work, picks, gflags, save):
    """captured triplets (pcnet dumps, burst:k, a 30 fps pair A = k-1, B = k+1, truth k) after two warm-up pairs of the
    same burst (k-4, k-2: hud_anchor's previous / history buffers), protect4 from the console's own hud_anchor.
    Edge: signed luminance error mid - truth (x 255) per column / row, 64 px bands. Ghost: |mid - truth| (RGB max x 255)
    in the ring 4..130 px outside the hud-file circle and in the band 2..64 px around static HUD outside it (pixels with
    A = B = truth within 4/255 and local contrast, i.e. the icons / text the frame keeps still)"""
    import torch
    import core as C
    import torch.nn.functional as F

    def dil(m, n):
        t_ = torch.from_numpy(m.astype(np.float32))[None, None]
        return F.max_pool2d(t_, 2 * n + 1, 1, n)[0, 0].numpy() > 0

    def box(a_, n):
        t_ = torch.from_numpy(a_.astype(np.float32))[None, None]
        return F.avg_pool2d(t_, 2 * n + 1, 1, n, count_include_pad=False)[0, 0].numpy()
    S.HUD, S.GFLAGS = True, gflags
    K = kernels(gen, work)
    rows = []
    for pk in picks:
        b, k = pk.split(':')
        k = int(k)
        g = C.to_gpu(C.load_burst(C.DUMPS / b))
        for kk in (k - 4, k - 2, k):
            with torch.no_grad():
                t = C.triplet(g, kk)
            A, B, vB, zA, zB, vAq = S.to_np(t)
            mid = K.frame(A, B, vB, zA, zB, vAq)['mid']
        P = protect_of(K)
        G = (t['G'].permute(1, 2, 0).cpu().numpy() * 255 + .5).astype(np.uint8)
        Gf = G.astype(np.float32).transpose(2, 0, 1) / 255
        Af = A.astype(np.float32).transpose(2, 0, 1) / 255
        Bf = B.astype(np.float32).transpose(2, 0, 1) / 255
        dm = (lum(mid) - lum(Gf)) * 255
        err = np.abs(mid - Gf).max(0) * 255
        y, x = np.mgrid[0:FH, 0:FW]
        r = np.hypot(x - HUD_C[0], y - HUD_C[1])
        ring = (r > HUD_R + 4) & (r <= HUD_R + 130)
        lb = lum(Bf)
        con = np.abs(lb - box(lb, 3)) > .04
        st = (np.abs(Af - Bf).max(0) < 4 / 255) & (np.abs(Gf - Bf).max(0) < 4 / 255) & con & (r > HUD_R + 8)
        st = dil(~dil(~st, 1), 1)             # opening: drop single pixels
        near = dil(st, 64) & ~dil(st, 2) & (r > HUD_R + 4)
        cm, rm = dm.mean(0), dm.mean(1)
        q = lambda m: (round(float(err[m].mean()), 2), round(float(np.quantile(err[m], .99)), 1),  # noqa: E731
                       round(float((err[m] > 40).mean() * 100), 2)) if m.any() else None
        rr = dict(src=f'{b}:{k}', gflags=gflags, vx=round(float(np.median(vB[0])), 1), vy=round(float(np.median(vB[1])), 1),
                  ring=q(ring), static_px=int(st.sum()), near_static=q(near),
                  L=round(float(cm[:64].mean()), 2), R=round(float(cm[-64:].mean()), 2),
                  T=round(float(rm[:64].mean()), 2), Bo=round(float(rm[-64:].mean()), 2),
                  absC=round(float(np.abs(dm[200:-200, 300:-300]).mean()), 2), all=q(np.ones_like(ring)),
                  prot_cells=int((P[..., 0] > 0).sum()), trust_cells=int((P[..., 1] > .6).sum()))
        print(rr, flush=True)
        rows.append(rr)
        if save:
            from PIL import Image
            out = Path(save); out.mkdir(parents=True, exist_ok=True)
            m8 = (np.clip(mid.transpose(1, 2, 0), 0, 1) * 255 + .5).astype(np.uint8)
            Image.fromarray(np.concatenate([G, m8], 0)[::2, ::2]).save(out / f'real_{b}_k{k}_g{gflags}.png')
            np.save(out / f'real_{b}_k{k}_g{gflags}_mid.npy', m8)
            np.save(out / f'real_{b}_k{k}_prot.npy', P)
    return rows


def ident(gens, works, picks, Ds):
    """bit identity of two kernel builds (base, fix) on the same frames: the float middle frame compared as bits, with
    hud236 off (gflags 4: must be equal everywhere) and on (12: equal except where a source was dropped); the pixels
    that differ are listed by their distance to the hud-file circle"""
    import torch
    import core as C
    frames_ = []
    for pk in picks:
        b, k = pk.split(':')
        g = C.to_gpu(C.load_burst(C.DUMPS / b))
        with torch.no_grad():
            frames_.append((pk, S.to_np(C.triplet(g, int(k)))))
        del g
    big = scene(FH + 800, FW + 800)
    for D in Ds:
        A, B, G, al = frames(big, D, 0)
        u8 = lambda I: (np.clip(I, 0, 1) * 255 + .5).astype(np.uint8)  # noqa: E731
        vB = np.zeros((2, FH, FW), np.float32); vB[0] = D
        z = np.full((FH, FW), .5, np.float32)
        vAq = np.zeros((2, QH, QW), np.float16); vAq[0] = D
        frames_.append((f'synth:D{D}', (u8(A), u8(B), vB, z, z, vAq)))
    y, x = np.mgrid[0:FH, 0:FW]
    r = np.hypot(x - HUD_C[0], y - HUD_C[1])
    for gf in (4, 12):
        S.HUD, S.GFLAGS = True, gf
        Ks = [S.Kernels(Path(g_), Path(f'{w_}_g{gf}')) for g_, w_ in zip(gens, works)]   # a loaded DLL cannot be rebuilt
        for tag, fr in frames_:
            mids = [K.frame(*fr)['mid'] for K in Ks]
            ne = (mids[0].view(np.uint32) != mids[1].view(np.uint32)).any(0)
            d8 = np.abs(np.floor(mids[0] * 255 + .5) - np.floor(mids[1] * 255 + .5)).max(0)
            print(dict(gflags=gf, src=tag, bits_ne=int(ne.sum()), u8_ne=int((d8 > 0).sum()),
                       ne_in_circle=int((ne & (r <= HUD_R)).sum()),
                       ne_r=(round(float(r[ne].min()), 1), round(float(r[ne].max()), 1)) if ne.any() else None), flush=True)
        del Ks


def main():
    a = sys.argv[1:]
    if a[0] == '--ident':
        gens, works = a[1].split(','), a[2].split(',')
        picks = a[a.index('--real') + 1].split(',') if '--real' in a else []
        Ds = [int(v) for v in a[a.index('--d') + 1].split(',')] if '--d' in a else [0, 100]
        return ident(gens, works, picks, Ds)
    gen, work = a[0], a[1]
    if '--real' in a:
        gf = int(a[a.index('--gflags') + 1]) if '--gflags' in a else 12
        save = a[a.index('--save') + 1] if '--save' in a else None
        return real(gen, work, a[a.index('--real') + 1].split(','), gf, save)
    Ds = [int(v) for v in a[a.index('--d') + 1].split(',')] if '--d' in a else [0, 30, 60, 100, 150, -100]
    Dy = int(a[a.index('--dy') + 1]) if '--dy' in a else 0
    gf = int(a[a.index('--gflags') + 1]) if '--gflags' in a else 12
    save = a[a.index('--save') + 1] if '--save' in a else None
    run(gen, work, Ds, Dy, gf, '--protect' in a, save)


if __name__ == '__main__':
    main()
