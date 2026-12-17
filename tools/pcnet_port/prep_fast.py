"""Fast-triplet cache (fast.py, m = 2: A = k-2, B = k+2, truth k, k in 5, 6) for the vq retrain, an option next to
prep_vq.py. Same burst list, val split (pcnet stats 'val') and crop recipe as pcnet prep.py (edge x2 with x3 near the
sky, hard (GMV error), rand, hud 15 %), crops only for train bursts.
Filters (pcnet filt.py rules on the fast triplet): dt of every frame the vectors span (k-5 .. k+2) in 14-20 ms; menu
from the normal triplet's row of the same k (same truth frame); static = median |vB| < 2 px (1 px per 33 ms); popin
= fast popin > 2 % and > 4x the burst's normal median + 1 %.
The crops hold the final vq inputs (no delta cache): u8 (n, 42, S, S) = 7 candidates (vq.candidates, WA1 of the given
variant), 5 splat candidates (splat_cands full=False on A's FP16 cell vectors, SA1 / SB1 = SA / SB), truth, 3 hole
flags; f16 (n, 11, S, S) = vB, vA (nearest cell), 7 log2 depths (vq).
Out: OUT/<burst>.npy, OUT/<burst>_f.npy, OUT/<burst>.json (crop meta), OUT/stats/<burst>.json (rows, all bursts).
Usage: PC_VARIANT=vq2 prep_fast.py OUT_DIR [--limit N]"""
import json, sys, threading, queue, time, random, glob, os
from pathlib import Path
import numpy as np
import torch
import torch.nn.functional as F
import vq
import core as C
import fast

VARIANT = os.environ.get('PC_VARIANT', 'vq2')
S = 256
M_ = 2


def normal_rows():
    st = {}
    for p in glob.glob('E:/ngfg/work/pcnet/stats/2026*.json'):
        for r in json.load(open(p)):
            if r.get('ver') == 2:
                st.setdefault(r['burst'], {})[r['k']] = r
    return st


@torch.no_grad()
def one(i, b, rows_n, rng):
    sys.path.insert(0, 'E:/ngfg/work/pcnet')
    import prep as P        # pick()
    g = C.to_gpu(b)
    med = float(np.median([r['popin'] for r in rows_n.values()]))
    val = next(iter(rows_n.values()))['val']
    rows, U, Fh, meta = [], [], [], []
    for k in fast.KS[M_]:
        rn = rows_n.get(k)
        if rn is None:
            continue
        t = fast.triplet(g, k, M_)
        r = dict(burst=b['name'], k=k, m=M_, val=val)
        r['dt_ok'] = fast.dt_ok(g['dt'], k, M_)
        r['vmed'] = float(t['vB'].norm(dim=0).median())
        r['vmed33'] = rn['vmed']
        c, z = C.candidates(t)
        G = t['G']
        res = torch.stack([(c[3 * j:3 * j + 3] - G).abs().mean(0) for j in range(C.NC)]).min(0)[0]
        blk = F.avg_pool2d(res[None, None], 16)[0, 0]
        r['popin'] = float((blk > .12).float().mean())
        gm, _ = C.gmv(t)
        e_g = (gm - G).abs().mean(0)
        r['err_gmv'] = float(e_g.mean())
        drop = []
        if not r['dt_ok']:
            drop.append('dt')
        if 'menu' in rn['drop']:
            drop.append('menu')
        if r['vmed'] < 2.0:
            drop.append('static')
        if r['popin'] > .02 and r['popin'] > 4 * med + .01:
            drop.append('popin')
        r['drop'] = drop
        rows.append(r)
        if drop or val:
            continue
        M = C.regions(t)
        e = C.edges(t['zG'], t['mvG']) & (t['mvG'].norm(dim=0) > 2)
        near_sky = C.dil(t['zG'] <= 0, 24)
        we = e.float() * (1 + 2 * near_sky.float()) * (~M['hud']).float()
        corners = [(p, 'edge') for p in P.pick(we, 2, rng)]
        corners += [(p, 'hard') for p in P.pick(F.avg_pool2d(e_g[None, None], 31, 1, 15)[0, 0] ** 2, 1, rng)]
        corners += [((rng.randrange(0, C.W - S + 1) // 4 * 4, rng.randrange(0, C.H - S + 1) // 4 * 4), 'rand')]
        if rng.random() < .15:
            corners.append(((C.HUD_C[0] - S // 2 + rng.randint(-8, 8) * 4 if C.HUD_C[0] > S // 2 else 0,
                             min(C.H - S, C.HUD_C[1] - S // 2 + rng.randint(-8, 8) * 4) // 4 * 4), 'hud'))
        cv, zv, vA = vq.candidates(t, VARIANT)
        sc, holes = C.splat_cands(dict(t, vA=t['vA'].half().float()), full=False)
        u8 = torch.cat((cv, sc, G, holes), 0).mul(255).add(.5).clamp(0, 255).byte()
        f16 = torch.cat((t['vB'], vA, zv), 0).half()
        for (x0, y0), kind in corners:
            x0 = max(0, min(C.W - S, x0)) // 4 * 4
            y0 = max(0, min(C.H - S, y0)) // 4 * 4
            U.append(u8[:, y0:y0 + S, x0:x0 + S].cpu().numpy())
            Fh.append(f16[:, y0:y0 + S, x0:x0 + S].cpu().numpy())
            meta.append(dict(k=k, m=M_, x0=x0, y0=y0, kind=kind))
    return rows, U, Fh, meta


def main():
    C.low_priority()
    torch.set_num_threads(2)
    out = Path(sys.argv[1]); (out / 'stats').mkdir(parents=True, exist_ok=True)
    st = normal_rows()
    bs = [(i, d) for i, d in enumerate(C.bursts()) if d.name in st]
    if '--limit' in sys.argv:
        bs = bs[:int(sys.argv[sys.argv.index('--limit') + 1])]
    todo = [(i, d) for i, d in bs if not (out / 'stats' / f'{d.name}.json').exists()]
    q = queue.Queue(maxsize=2)

    def reader():
        for i, d in todo:
            try:
                q.put((i, C.load_burst(d)))
            except Exception as ex:      # noqa: BLE001
                print('read fail', d.name, ex, flush=True)
                q.put((i, None))
        q.put(None)
    threading.Thread(target=reader, daemon=True).start()
    t0, n = time.time(), 0
    while True:
        it = q.get()
        if it is None:
            break
        i, b = it
        if b is None:
            continue
        rows, U, Fh, meta = one(i, b, st[b['name']], random.Random(100000 + i))
        name = b['name']
        if U:
            np.save(out / f'{name}.npy', np.stack(U))
            np.save(out / f'{name}_f.npy', np.stack(Fh))
            (out / f'{name}.json').write_text(json.dumps(meta))
        (out / 'stats' / f'{name}.json').write_text(json.dumps(rows))
        n += 1
        if n % 10 == 0:
            el = time.time() - t0
            print(f'{n}/{len(todo)} {el:.0f}s eta {el / n * (len(todo) - n):.0f}s last {name} crops {len(U)} '
                  f'drop {[r["drop"] for r in rows]} vmed {[round(r["vmed"]) for r in rows]}', flush=True)
        torch.cuda.empty_cache()
    print('done', flush=True)


if __name__ == '__main__':
    main()
