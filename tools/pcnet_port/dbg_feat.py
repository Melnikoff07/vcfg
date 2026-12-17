"""Debug: the 38 qfeat2 features straight out of the pc_feat kernel (l0 replaced by a one-hot selection + 8, so relu
keeps them; FP16 storage, |error| < 4e-3 at 8) against torch's, on one PC val triplet. Prints per feature the max
|diff| (torch with rint nearest) and the worst cells.
Usage: dbg_feat.py GEN_DIR WORK_DIR BURST K"""
import json, shutil, sys
from pathlib import Path
import numpy as np
import torch
import shader_check as S
import vq
import core as C
import model as M
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'classic' / 'canvas'))
import pcnet                      # noqa: E402
from emit import IR               # noqa: E402
from graph import Buffer          # noqa: E402


def gen_variant(gen, out, chunk):
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(gen, out)
    man = json.loads((gen / 'manifest.json').read_text())
    bufs = {n: Buffer(**{k: v for k, v in b.items()}) for n, b in man['buffers'].items()}
    idx = {n: i for i, n in enumerate(bufs)}
    st = next(s for s in man['steps'] if s['name'] == 'pc_feat')
    W = dict(pcnet.weights())
    w0 = np.zeros((12, 38, 1, 1)); b0 = np.full(12, 8.0)
    for o in range(12):
        j = 12 * chunk + o
        if j < 38:
            w0[o, j] = 1
    W['l0.weight'], W['l0.bias'] = w0.tolist(), b0.tolist()
    pcnet._W = W
    ir = IR(bufs, idx)
    pcnet.pc_feat(ir, st)
    (out / 'ir' / 'pc_feat.ll').write_text(ir.finish())
    pcnet._W = None


@torch.no_grad()
def main():
    gen, work, b, k = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], int(sys.argv[4])
    g = C.to_gpu(C.load_burst(C.DUMPS / b))
    t = C.triplet(g, k)
    orig = C.fetch

    def fetch_rint(img, X, Y, mode='bilinear'):
        if mode != 'nearest':
            return orig(img, X, Y, mode)
        h, w = img.shape[-2:]
        return img[:, torch.round(Y.clamp(0, h - 1)).long(), torch.round(X.clamp(0, w - 1)).long()]
    C.fetch = fetch_rint
    cc, f, hl = vq.all_inputs(t)
    x = M.qfeat2(cc[None], f[None], hl[None])[0].cpu().numpy()
    C.fetch = orig
    feats = np.zeros_like(x)
    for chunk in range(4):
        var = work.parent / f'gen_dbg{chunk}'
        gen_variant(gen, var, chunk)
        K = S.Kernels(var, work.parent / f'cpu_dbg{chunk}')
        sh = K.frame(*S.to_np(t))
        for o in range(12):
            j = 12 * chunk + o
            if j < 38:
                feats[j] = sh['h0'][o] - 8
    d = np.abs(feats - x)
    for j in range(38):
        yy, xx = np.unravel_index(d[j].argmax(), d[j].shape)
        print(f'feat {j:2d} max {d[j].max():.4f} cells>0.01 {int((d[j] > .01).sum()):5d} worst ({xx},{yy}) '
              f'torch {x[j, yy, xx]:.4f} shader {feats[j, yy, xx]:.4f}')
    np.save(work.parent / 'dbg_feats.npy', np.stack([feats, x]))


if __name__ == '__main__':
    main()
