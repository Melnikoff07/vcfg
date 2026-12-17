"""4x4-cell blockiness of the generated middle frame: mean |o(x) - o(x-1)| across cell borders (x % 4 == 0, both axes)
over the same inside cells, minus the truth's ratio (0 = no cell grid). Also the share of 4x4 cells whose output
is > 24/255 from the truth on average while both m2q and GMV are within 12/255 ('new block errors').
Usage: blocky.py M2Q_RUN VQ_RUN [VQ2_RUN] --fast N"""
import sys
import numpy as np
import torch
import torch.nn.functional as F
import vq
import core as C
import evaluate as E


def ratio(o):
    g = o.mean(0)
    dx = (g[:, 1:] - g[:, :-1]).abs(); dy = (g[1:] - g[:-1]).abs()
    xb = torch.arange(1, g.shape[1], device=g.device) % 4 == 0
    yb = torch.arange(1, g.shape[0], device=g.device) % 4 == 0
    e = float(dx[:, xb].mean() + dy[yb].mean()); i = float(dx[:, ~xb].mean() + dy[~yb].mean())
    return e / max(i, 1e-9)


@torch.no_grad()
def main():
    runs = [a for a in sys.argv[1:] if not a.startswith('--') and not a.isdigit()]
    nets = {f'net{j}': (E.load_net(r) if j == 0 else vq.load_net(r)) for j, r in enumerate(runs)}
    if '--masks' in sys.argv:            # the last run with the runtime candidate masks (A0 / B0 off, WA1 off)
        import copy
        last = nets[f'net{len(runs) - 1}']
        for tag, drop in (('noAB', (5, 6)), ('noWA1', (4,))):
            n2 = copy.deepcopy(last); n2.drop = drop; nets[tag] = n2
    n = int(sys.argv[sys.argv.index('--fast') + 1])
    import json, glob
    R = []
    for p in glob.glob('E:/ngfg/work/pcnet/stats/2026*.json'):
        R += [(r['vmed'], r['burst'], r['k']) for r in json.load(open(p)) if r.get('ver') == 2 and r['val'] and not r['drop']]
    R.sort(reverse=True)
    acc = {}
    for _, b, k in R[:n]:
        g = C.to_gpu(C.load_burst(C.DUMPS / b))
        t = C.triplet(g, k)
        c, z, sc, holes = E.all_cands(t)
        outs = {'truth': t['G'], 'GMV': C.gmv(t)[0]}
        inp = {}
        for name, net in nets.items():
            if name == 'net0':
                outs[name] = E.run_net(net, c, t, z, sc, holes)[0]
                continue
            v = net.variant              # each net on the inputs it was trained on (vq2: bilinear WA1)
            if v not in inp:
                inp[v] = vq.all_inputs(t, v)
            cc, f, hl = inp[v]
            outs[name] = net(cc[None], f[None], hl[None])[0][0].clamp(0, 1)
        err = {m: F.avg_pool2d((o - t['G']).abs().mean(0)[None, None], 4)[0, 0] for m, o in outs.items()}
        ok = (err['net0'] < 12 / 255) & (err['GMV'] < 12 / 255)
        line = [b, k]
        for m, o in outs.items():
            r = ratio(o) - ratio(t['G'])
            nb = float(((err[m] > 24 / 255) & ok).float().mean() * 100)
            a = acc.setdefault(m, [0, 0, 0]); a[0] += r; a[1] += nb; a[2] += 1
            line.append(f'{m} {r:+.3f} {nb:.3f}%')
        print(*line, flush=True)
        del g
    print('mean blockiness / new-block-error %:', {m: (round(a[0] / a[2], 4), round(a[1] / a[2], 4)) for m, a in acc.items()})


if __name__ == '__main__':
    main()
