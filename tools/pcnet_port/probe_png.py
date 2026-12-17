"""Side by side on the probe3 crops: A | B | console GMV (MID) | CPU kernels (vq) | torch vq, 416x416 each.
vA := vB (no A vector in the dump) unless --vzero (vA = 0) or --vshift (vA = B's vector of the crop shifted 8 px).
Usage: probe_png.py GEN_DIR WORK_DIR RUN_DIR OUT_DIR [--vzero]"""
import sys
from pathlib import Path
import numpy as np
import torch
from PIL import Image
import shader_check as S
import core as C
import evaluate as E
sys.path.insert(0, 'E:/ngfg/work/probe3/tools/probe3')
import read as R      # noqa: E402


@torch.no_grad()
def main():
    gen, work, run, out = (Path(a) for a in sys.argv[1:5])
    out.mkdir(parents=True, exist_ok=True)
    K = S.Kernels(gen, work)
    net = E.load_net(run)
    for p in sorted(Path('E:/ngfg/work/probe3_run1').glob('r*_s*.bin')):
        d = R.load(p)
        W, x0, y0 = d['W'], d['x0'], d['y0']

        def put(a, ch):
            o = torch.zeros((ch, C.H, C.W), device=C.DEV)
            o[:, y0:y0 + W, x0:x0 + W] = torch.from_numpy(np.ascontiguousarray(a)).to(C.DEV).float().reshape(W, W, ch).permute(2, 0, 1)
            return o
        vB = torch.nan_to_num(put(d['VEL'], 2), 0, 0, 0).clamp(-1024, 1024)
        vA = torch.zeros_like(vB) if '--vzero' in sys.argv else vB.clone()
        t = dict(A=put(d['A'][..., :3], 3) / 255, B=put(d['B'][..., :3], 3) / 255, vB=vB, vA=vA,
                 zB=put(d['DEPTH'], 1)[0], zA=put(d['PRE'], 1)[0])
        sh = K.frame(*S.to_np(t))
        ref = S.torch_ref(net, t)
        crop = lambda a: np.clip(a[:, y0:y0 + W, x0:x0 + W].transpose(1, 2, 0) * 255 + .5, 0, 255).astype(np.uint8)  # noqa: E731
        tiles = [d['A'][..., :3], d['B'][..., :3], d['MID'][..., :3], crop(sh['mid']), crop(ref['mid'])]
        Image.fromarray(np.concatenate(tiles, 1)).save(out / f'{p.stem}.png')
        print(p.stem, flush=True)


if __name__ == '__main__':
    main()
