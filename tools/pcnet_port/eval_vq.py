"""Val (pcnet evaluate.py protocol: 43 val bursts, 169 kept triplets, regions from the true middle frame, output as
UNORM8) for: GMV f2596069 (torch port), m2q (its own full-res A inputs), m2q fed the vq inputs (no retrain), vq (the
retrain on the vq inputs). Usage: eval_vq.py M2Q_RUN VQ_RUN OUT.json [--limit N]"""
import json, sys, threading, queue
from pathlib import Path
import numpy as np
import torch
import vq
import os as _os
vq.VARIANT = _os.environ.get('PC_VARIANT', 'vq')
import core as C
import evaluate as E
import filt


@torch.no_grad()
def main():
    C.low_priority()
    m2q, vqn = E.load_net(sys.argv[1]), vq.load_net(sys.argv[2])
    out = Path(sys.argv[3])
    keep = filt.decide(val=True)
    vb = sorted({b for (b, k) in keep})
    if '--limit' in sys.argv:
        vb = vb[:int(sys.argv[sys.argv.index('--limit') + 1])]
    meths = ['GMV', 'm2q', 'm2q_vqin', 'vq', 'vq_noAB', 'vq_noWA1']
    acc = {m: {} for m in meths}
    per = []
    q = queue.Queue(maxsize=2)

    def reader():
        for b in vb:
            q.put(C.load_burst(C.DUMPS / b))
        q.put(None)
    threading.Thread(target=reader, daemon=True).start()
    while True:
        b = q.get()
        if b is None:
            break
        g = C.to_gpu(b)
        for k in range(3, 8):
            if not keep.get((b['name'], k)):
                continue
            t = C.triplet(g, k)
            c, z, sc, holes = E.all_cands(t)
            outs = {'GMV': C.gmv(t)[0], 'm2q': E.run_net(m2q, c, t, z, sc, holes)[0]}
            cc, f, hl = vq.all_inputs(t, vqn.variant)     # the vq net's own inputs
            import copy
            nab = copy.deepcopy(vqn); nab.drop = (5, 6)
            nwa = copy.deepcopy(vqn); nwa.drop = (4,)
            for n, net in (('m2q_vqin', m2q), ('vq', vqn), ('vq_noAB', nab), ('vq_noWA1', nwa)):
                outs[n] = net(cc[None], f[None], hl[None])[0][0].clamp(0, 1)
            Mk = C.regions(t)
            allc = torch.cat((c, sc), 0)
            near = torch.stack([(allc[3 * j:3 * j + 3] - t['G']).abs().mean(0) for j in range(12)]).min(0)[0]
            gh_base = Mk['ring'] & (near < 8 / 255)
            row = dict(burst=b['name'], k=k)
            for m, o in outs.items():
                o = E.q8(o)
                st = C.err_stats(o, t['G'], Mk)
                gh = gh_base & ((o - t['G']).abs().mean(0) > 20 / 255)
                st['ghost'] = (float(gh.sum()), 0.0, int(Mk['ring'].sum()))
                row[m] = st
                for r, (l1, se, n) in st.items():
                    a = acc[m].setdefault(r, [0., 0., 0, []])
                    a[0] += l1; a[1] += se; a[2] += n
                    if n:
                        a[3].append(10 * np.log10(1 / max(se / n, 1e-10)))
            per.append(row)
        print(b['name'], ' '.join(f'{m} {row[m]["full"][0] / row[m]["full"][2] * 255:.2f}' for m in meths), flush=True)
    summ = {}
    for m in meths:
        summ[m] = {r: dict(L1x255=a[0] / max(a[2], 1) * 255, PSNR_pooled=10 * np.log10(1 / max(a[1] / max(a[2], 1), 1e-12)),
                           pixels=a[2]) for r, a in acc[m].items()}
        a = acc[m]['ghost']
        summ[m]['ghost']['pct'] = 100 * a[0] / max(a[2], 1)
    out.write_text(json.dumps(dict(triplets=len(per), bursts=len(vb), summary=summ, per=per), indent=1))
    print('triplets', len(per))
    for r in ('full', 'ring', 'sky', 'hud'):
        print(r, ' | '.join(f'{m}: {summ[m][r]["L1x255"]:.3f} / {summ[m][r]["PSNR_pooled"]:.2f}' for m in meths))
    print('ghost %', ' | '.join(f'{m}: {summ[m]["ghost"]["pct"]:.2f}' for m in meths))


if __name__ == '__main__':
    main()
