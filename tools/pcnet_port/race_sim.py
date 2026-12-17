"""What the console would show if the game's velocity / depth targets changed while the long pcnet passes still read
them: the CPU kernels run the frame in order, but before pc_feat (and pc_out) the velocity and depth textures are
replaced in random 64x64-pixel tiles (fraction F) by the NEXT game frame's ('next') or by zeros ('clear').
Also 'poison' = clean run with a NaN-filled pool (reads of unwritten bytes). Writes PNG: truth | clean | corrupted.
Usage: race_sim.py GEN_DIR WORK_DIR RUN_DIR OUT_DIR BURST K [F]"""
import sys
from pathlib import Path
import numpy as np
import torch
from PIL import Image
import shader_check as S
import core as C

TILE = 64


def main():
    gen, work, run, out = (Path(a) for a in sys.argv[1:5])
    b, k = sys.argv[5], int(sys.argv[6])
    frac = float(sys.argv[7]) if len(sys.argv) > 7 else .05
    out.mkdir(parents=True, exist_ok=True)
    K = S.Kernels(gen, work)
    g = C.to_gpu(C.load_burst(C.DUMPS / b))
    with torch.no_grad():
        t = C.triplet(g, k)
        tn = C.triplet(g, k + 2)            # the next game frame (30 fps): its B
    A, B, vB, zA, zB, vAq = S.to_np(t)
    vN, zN = tn['vB'].cpu().numpy().astype(np.float32), tn['zB'].cpu().numpy()
    rng = np.random.default_rng(1)
    th, tw = 1088 // TILE + 1, 1920 // TILE
    pick = np.kron(rng.random((th, tw)) < frac, np.ones((TILE, TILE), bool))[:1080, :1920]
    G = (t['G'].permute(1, 2, 0).cpu().numpy() * 255 + .5).astype(np.uint8)
    clean = K.frame(A, B, vB, zA, zB, vAq)['mid']
    rows = [G, (clean.transpose(1, 2, 0) * 255 + .5).clip(0, 255).astype(np.uint8)]
    for mode in ('next', 'clear'):
        v2 = vB.copy(); z2 = zB.copy()
        if mode == 'next':
            v2[:, pick] = vN[:, pick]; z2[pick] = zN[pick]
        else:
            v2[:, pick] = 0; z2[pick] = 0
        v4 = np.zeros((1080, 1920, 4), np.float32); v4[..., 0] = v2[0]; v4[..., 1] = v2[1]
        z4 = np.zeros((1080, 1920, 4), np.float32); z4[..., 0] = z2
        K.late = {'pc_feat': (v4, z4)}
        mid = K.frame(A, B, vB, zA, zB, vAq)['mid']
        K.late = None
        d = np.abs(mid - clean).max(0) * 255
        print(mode, 'pixels changed > 8/255: %.2f %%' % ((d > 8).mean() * 100), 'tiles hit %.2f %%' % (pick.mean() * 100))
        rows.append((mid.transpose(1, 2, 0) * 255 + .5).clip(0, 255).astype(np.uint8))
    Image.fromarray(np.concatenate(rows, 1)[::2, ::2]).save(out / f'race_{b}_k{k}.png')
    y0, x0 = 300, 700
    Image.fromarray(np.concatenate([r[y0:y0 + 400, x0:x0 + 500] for r in rows], 1)).save(out / f'race_{b}_k{k}_crop.png')


if __name__ == '__main__':
    main()
