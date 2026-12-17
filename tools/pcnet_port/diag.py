"""Where the CPU kernels and torch differ on one PC val triplet: worst h0 cells, and per qfeat2 feature which torch
inputs change when the nearest-pixel rule is swapped (grid_sample nearest vs rint of the pixel coordinate).
Usage: diag.py GEN_DIR WORK_DIR RUN_DIR BURST K"""
import sys
from pathlib import Path
import numpy as np
import torch
import torch.nn.functional as F
import shader_check as S
import vq
import core as C
import model as M
import evaluate as E


@torch.no_grad()
def main():
    gen, work, run, b, k = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], int(sys.argv[5])
    K = S.Kernels(gen, work)
    net = E.load_net(run)
    g = C.to_gpu(C.load_burst(C.DUMPS / b))
    t = C.triplet(g, k)
    sh = K.frame(*S.to_np(t))
    ref = S.torch_ref(net, t)
    d = np.abs(sh['h0'] - ref['h0']).max(0)
    print('cells |dh0| > 1e-2:', int((d > 1e-2).sum()), '> 1e-1:', int((d > .1).sum()), 'of', d.size)
    ys, xs = np.unravel_index(np.argsort(-d.ravel())[:10], d.shape)
    for y, x in zip(ys, xs):
        print(f'cell ({x},{y}) dh0 {d[y, x]:.4f}')
    # torch features with exact rint nearest instead of grid_sample nearest
    def fetch_rint(img, X, Y, mode='bilinear'):
        if mode != 'nearest':
            return orig(img, X, Y, mode)
        h, w = img.shape[-2:]
        ix = torch.round(X.clamp(0, w - 1)).long(); iy = torch.round(Y.clamp(0, h - 1)).long()
        return img[:, iy, ix]
    orig = C.fetch
    cc, f, hl = vq.all_inputs(t)
    x0 = M.qfeat2(cc[None], f[None], hl[None])[0]
    C.fetch = fetch_rint
    cc2, f2, hl2 = vq.all_inputs(t)
    x1 = M.qfeat2(cc2[None], f2[None], hl2[None])[0]
    C.fetch = orig
    h1 = F.relu(net.l0(x1[None]))[0].cpu().numpy()
    d1 = np.abs(sh['h0'] - h1).max(0)
    print('with rint nearest in torch: cells |dh0| > 1e-2:', int((d1 > 1e-2).sum()), '> 1e-1:', int((d1 > .1).sum()),
          'max', float(d1.max()))
    fd = (x1 - x0).abs().amax((1, 2)).cpu().numpy()
    print('feature max change rint vs grid_sample:', np.round(fd, 4).tolist())
    ys, xs = np.unravel_index(np.argsort(-d1.ravel())[:5], d1.shape)
    for y, x in zip(ys, xs):
        print(f'after rint: cell ({x},{y}) dh0 {d1[y, x]:.4f}')


if __name__ == '__main__':
    main()
