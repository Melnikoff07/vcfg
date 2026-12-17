"""Offline proof for gvfit (REPORT_GVCAL.txt section 1): per frame pair of the CUSA08519 PC captures, the 64 canvas check
cells (x = 7 + 59 i, y = 5 + 33 j on the 480x270 quarter grid, as gmv_resolve's gmv_stats) with
  own flow  - our block matching B -> A (display px, as the canvas' own flow: B pixel p came from p + d in A),
  e0 / eown - mean |A - B| of the quarter cell RGB without / with the own flow (point samples, as gmv_stats),
  raw       - the game's velocity at the cell (display px, current -> previous) = the truth the conventions are made from.
Writes one npz per run; numpy only. Usage: features.py OUT.npz [--every N] [--max-bursts M]"""
import sys, argparse
from pathlib import Path
import numpy as np
sys.path.insert(0, 'E:/ngfg/work/camdepth')
import dumps as D

QW, QH, W, H = 480, 270, 1920, 1080
CX = 7 + 59 * np.arange(8)
CY = 5 + 33 * np.arange(8)
R4 = 32          # coarse search, quarter cells (+-128 display px)
B4 = 4           # half block, quarter cells (8x8 quarter = 32x32 px)
RF = 5           # fine search around the coarse result, display px
BF = 16          # half block, display px


def luma(c):
    return (c[..., 0] * .299 + c[..., 1] * .587 + c[..., 2] * .114).astype(np.float32) / 255.0


def quarter(img):
    h, w = img.shape[:2]
    return img.reshape(h // 4, 4, w // 4, 4, *img.shape[2:]).mean((1, 3))


def bilin(img, x, y):
    x = np.clip(x, 0, img.shape[1] - 1.001); y = np.clip(y, 0, img.shape[0] - 1.001)
    x0, y0 = np.floor(x).astype(int), np.floor(y).astype(int)
    fx, fy = x - x0, y - y0
    if img.ndim == 3:
        fx, fy = fx[..., None], fy[..., None]
    return (img[y0, x0] * (1 - fx) * (1 - fy) + img[y0, x0 + 1] * fx * (1 - fy) +
            img[y0 + 1, x0] * (1 - fx) * fy + img[y0 + 1, x0 + 1] * fx * fy)


def match(LA, LB, LA4, LB4, cx, cy):
    """B block at quarter cell (cx, cy) -> displacement d (display px) into A, B pixel p ~ A(p + d)"""
    pad = R4 + B4
    A4p = np.pad(LA4, pad, constant_values=np.nan)
    b = LB4[max(cy - B4, 0):cy + B4, max(cx - B4, 0):cx + B4]
    by0, bx0 = max(cy - B4, 0), max(cx - B4, 0)
    hb, wb = b.shape
    win = A4p[by0 + pad - R4:by0 + pad + R4 + hb, bx0 + pad - R4:bx0 + pad + R4 + wb]
    sw = np.lib.stride_tricks.sliding_window_view(win, (hb, wb))       # (2R4+1, 2R4+1, hb, wb)
    sad = np.abs(sw - b).mean((2, 3))
    sad = np.where(np.isnan(sad), np.inf, sad)
    iy, ix = np.unravel_index(np.argmin(sad), sad.shape)
    d4 = np.array([ix - R4, iy - R4], np.float32) * 4.0
    # fine: full resolution block around the cell centre
    px, py = 4 * cx + 2, 4 * cy + 2
    y0, y1, x0, x1 = max(py - BF, 0), min(py + BF, H), max(px - BF, 0), min(px + BF, W)
    bf = LB[y0:y1, x0:x1]
    best, bd = np.inf, (0, 0)
    sads = np.full((2 * RF + 1, 2 * RF + 1), np.inf, np.float32)
    for oy in range(-RF, RF + 1):
        for ox in range(-RF, RF + 1):
            dx, dy = int(d4[0]) + ox, int(d4[1]) + oy
            if y0 + dy < 0 or y1 + dy > H or x0 + dx < 0 or x1 + dx > W:
                continue
            s = np.abs(LA[y0 + dy:y1 + dy, x0 + dx:x1 + dx] - bf).mean()
            sads[oy + RF, ox + RF] = s
            if s < best:
                best, bd = s, (dx, dy)
    j, i = bd[1] - int(d4[1]) + RF, bd[0] - int(d4[0]) + RF
    sub = [0.0, 0.0]
    if 0 < i < 2 * RF and np.isfinite(sads[j, i - 1]) and np.isfinite(sads[j, i + 1]):
        l, c, r = sads[j, i - 1], sads[j, i], sads[j, i + 1]
        den = l - 2 * c + r
        sub[0] = 0.5 * (l - r) / den if den > 1e-9 else 0.0
    if 0 < j < 2 * RF and np.isfinite(sads[j - 1, i]) and np.isfinite(sads[j + 1, i]):
        u, c, dd = sads[j - 1, i], sads[j, i], sads[j + 1, i]
        den = u - 2 * c + dd
        sub[1] = 0.5 * (u - dd) / den if den > 1e-9 else 0.0
    d = np.array([bd[0] + np.clip(sub[0], -.5, .5), bd[1] + np.clip(sub[1], -.5, .5)], np.float32)
    s0 = np.abs(LA[y0:y1, x0:x1] - bf).mean()
    tex = np.abs(np.diff(bf, axis=1)).mean() + np.abs(np.diff(bf, axis=0)).mean()
    return d, best, s0, tex


def cells(CA, CB, mvB, extra=None):
    """CA / CB RGB float 0..1 (H, W, 3), mvB (H, W, 2) raw at B. Returns dict of (64, k) arrays"""
    LA, LB = luma(CA), luma(CB)
    LA4, LB4 = quarter(LA), quarter(LB)
    A4, B4c = quarter(CA), quarter(CB)
    out = {k: [] for k in ('f', 'e0', 'eown', 'sad', 'sad0', 'tex', 'raw', 'pos')}
    for cy in CY:
        for cx in CX:
            d, sad, sad0, tex = match(LA, LB, LA4, LB4, cx, cy)
            b = B4c[cy, cx]
            a0 = A4[cy, cx]
            aw = bilin(A4, np.float32(cx + d[0] / 4), np.float32(cy + d[1] / 4))
            out['f'].append(d)
            out['e0'].append(np.abs(a0 - b).mean())
            out['eown'].append(np.abs(aw - b).mean())
            out['sad'].append(sad); out['sad0'].append(sad0); out['tex'].append(tex)
            out['raw'].append(mvB[4 * cy + 2, 4 * cx + 2])
            out['pos'].append((cx, cy))
    return {k: np.array(v, np.float32) for k, v in out.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('out')
    ap.add_argument('--every', type=int, default=11)
    ap.add_argument('--max-bursts', type=int, default=40)
    a = ap.parse_args()
    bursts = D.pc_bursts()[::a.every][:a.max_bursts]
    rec = []
    far = None
    for bi, bd in enumerate(bursts):
        files, dt = D.pc_files(bd)
        ks = sorted(k for k, e in files.items() if 'bb' in e and 'mv' in e)
        if len(ks) < 2:
            continue
        col, mv = {}, {}
        for k in ks:
            col[k] = D.pc_color(bd, files[k]).astype(np.float32) / 255.0
            mv[k] = D.pc_mv(bd, files[k])
        for k in ks[1:]:
            if k - 1 not in col:
                continue
            A, B = col[k - 1], col[k]
            r = dict(kind='real', burst=bd.name, k=k, **cells(A, B, mv[k]))
            # the previous frame's vectors (a stale copy of the buffer)
            r['raw_stale'] = cells_raw(mv[k - 1])
            # not a velocity buffer: (luma, chroma) of B at the cell
            lb = luma(B)
            r['raw_img'] = np.array([(lb[4 * cy + 2, 4 * cx + 2], B[4 * cy + 2, 4 * cx + 2, 0] - B[4 * cy + 2, 4 * cx + 2, 2])
                                     for cy in CY for cx in CX], np.float32)
            rec.append(r)
        # negatives, one per burst: still (B = A), fade (B = 0.6 A), scene cut (A from the previous burst)
        k = ks[len(ks) // 2]
        B = col[k]
        rec.append(dict(kind='still', burst=bd.name, k=k, **cells(B, B, mv[k])))
        rec.append(dict(kind='fade', burst=bd.name, k=k, **cells(B, B * 0.6, mv[k])))
        rec.append(dict(kind='fadein', burst=bd.name, k=k, **cells(B * 0.5, B, mv[k])))
        if far is not None:
            rec.append(dict(kind='cut', burst=bd.name, k=k, **cells(far, B, mv[k])))
        far = col[ks[-1]]
        print(f'{bi + 1}/{len(bursts)} {bd.name}: {len(rec)} records', flush=True)
    keys = sorted({k for r in rec for k in r if isinstance(r[k], np.ndarray)})
    np.savez_compressed(a.out, kind=np.array([r['kind'] for r in rec]), burst=np.array([r['burst'] for r in rec]),
                        k=np.array([r['k'] for r in rec]),
                        **{key: np.stack([r.get(key, np.full_like(rec[0][key], np.nan)) for r in rec]) for key in keys})


def cells_raw(mvB):
    return np.array([mvB[4 * cy + 2, 4 * cx + 2] for cy in CY for cx in CX], np.float32)


if __name__ == '__main__':
    main()
