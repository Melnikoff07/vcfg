"""Offline proof of gvfit (see features.py): the game's raw velocity at the 64 check cells turned into each convention
the walk knows (and two it does not), fed with our block-matching flow to the reference decider (gvfit_ref.py).
Reports frames until a correct stable decision, wrong decisions, and decisions on still / fade / scene-cut / non-velocity
frames. Usage: simulate.py FEATURES.npz [--sessions N] [--seed S]"""
import argparse, sys
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parent))
import gvfit_ref as G

W, H = 1920.0, 1080.0


def conv(name):
    """raw value from the display-px velocity m (current -> previous) and the expected decision name"""
    f16 = lambda v: v.astype(np.float16).astype(np.float32)
    u16 = lambda v: np.round(np.clip(v, 0, 1) * 65535) / 65535
    return {
        'px': (7, lambda m: f16(m), 'px'),
        'uv': (7, lambda m: f16(m / [W, H]), 'uv'),
        '-px': (7, lambda m: f16(-m), '-px'),
        '-uv': (7, lambda m: f16(-m / [W, H]), '-uv'),
        '-ndc': (7, lambda m: f16(-2 * m / [W, H]), '-ndc'),
        '+ndc': (7, lambda m: f16(m * [2 / W, -2 / H]), '+ndc'),
        'half-res px': (7, lambda m: f16(m / 2), 'px*2'),
        '-half-res px': (7, lambda m: f16(-m / 2), '-px*2'),
        'ndc y-down': (7, lambda m: f16(m * [2 / W, 2 / H]), 'fit'),       # not in the walk list
        'u-uv (UNORM)': (0, lambda m: u16((m / [W, H] + 1) / 2), 'u-uv'),
        'snorm -uv': (1, lambda m: np.round(np.clip(-m / [W, H], -1, 1) * 32767) / 32767, '-uv'),
    }[name]


def stats(rec, i, raw):
    st = np.zeros((64, 12), np.float32)
    st[:, 1] = rec['e0'][i]
    st[:, 4:6] = rec['f'][i]
    st[:, 6:8] = raw
    st[:, 8] = rec['eown'][i]
    return st


def run(rec, order, num, rawfn, jitter, rng, limit=None, extra=None, want=None, log=None):
    """first decision (d, frames, informative frames); with want: a wrong decision is excluded (as the canvas check
    failing it would) and the fit goes on; log gets (first wrong names, frames until the wanted one or None)"""
    g = G.GvFit(num)
    first = None
    wrong = []
    for n, i in enumerate(order):
        m = rec['raw'][i].copy() if extra is None else rec[extra][i].copy()
        if jitter:
            m = m + rng.uniform(-.5, .5, 2).astype(np.float32)
        d = g.add(stats(rec, i, rawfn(m)))
        if d is not None:
            if first is None:
                first = (d, n + 1, g.inf)
            if want is None or d[0] == want:
                if log is not None:
                    log.append((wrong, n + 1))
                return first
            wrong.append(d[0])
            g.excluded.add(d[0]); g.decided = None; g.last = None; g.stable = 0
        if limit and n + 1 >= limit:
            break
    if log is not None:
        log.append((wrong, None))
    return first if first else (None, len(order), g.inf)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('feat')
    ap.add_argument('--sessions', type=int, default=24)
    ap.add_argument('--seed', type=int, default=1)
    a = ap.parse_args()
    z = np.load(a.feat)
    rec = {k: z[k] for k in z.files}
    kind = rec['kind']
    real = np.where(kind == 'real')[0]
    neg = {k: np.where(kind == k)[0] for k in ('still', 'fade', 'fadein', 'cut')}
    rng = np.random.default_rng(a.seed)
    # moving share of the real pairs (diagnostic)
    use = np.array([G.usable(stats(rec, i, rec['raw'][i])).sum() for i in range(len(kind))])
    print(f'pairs: real {len(real)}, informative (>= {G.MIN_CELLS} usable cells) {int((use[real] >= G.MIN_CELLS).sum())}, '
          f'usable cells per real pair median {np.median(use[real]):.0f}')
    for k, ix in neg.items():
        print(f'  {k}: {len(ix)} pairs, informative {int((use[ix] >= G.MIN_CELLS).sum())}, usable cells max {use[ix].max() if len(ix) else 0}')
    # own flow vs truth (how good is our block matching)
    err = np.abs(rec['f'][real] - rec['raw'][real])
    u = np.stack([G.usable(stats(rec, i, rec['raw'][i])) for i in real])
    print(f'own flow error on usable cells: median {np.median(err[u]):.2f} px, p90 {np.percentile(err[u], 90):.2f} px, '
          f'share within 2 px {np.mean(err[u].max(1) <= 2):.2f}')
    names = ['px', 'uv', '-px', '-uv', '-ndc', '+ndc', 'half-res px', '-half-res px', 'ndc y-down', 'u-uv (UNORM)', 'snorm -uv']
    print('\nA. real pairs, sessions start at random points of the time-ordered sequence (bursts ~8 pairs, seconds apart)')
    print(f'{"convention":16s} {"jit":3s} {"correct":>8s} {"wrong":>6s} {"none":>5s} {"frames med":>10s} {"p90":>5s} '
          f'{"max":>5s} {"inf.med":>7s}  wrong answers')
    for nm in names:
        num, fn, want = conv(nm)
        for jit in (0, 1):
            res = []
            for s in range(a.sessions):
                st0 = rng.integers(0, len(real))
                order = np.roll(real, -st0)
                lg = []
                d, nfr, ninf = run(rec, order, num, fn, jit, rng, want=want, log=lg)
                res.append((d, nfr, ninf, lg[0]))
            ok = [r for r in res if r[0] is not None and r[0][0] == want]
            wr = [r for r in res if r[0] is not None and r[0][0] != want]
            no = [r for r in res if r[0] is None]
            fr = np.array([r[1] for r in ok]) if ok else np.array([0])
            fi = np.array([r[2] for r in ok]) if ok else np.array([0])
            fin = [r[3][1] for r in wr if r[3][1] is not None]
            print(f'{nm:16s} {jit:3d} {len(ok):8d} {len(wr):6d} {len(no):5d} {np.median(fr):10.0f} {np.percentile(fr, 90):5.0f} '
                  f'{fr.max():5.0f} {np.median(fi):7.0f}  {sorted({r[0][0] for r in wr})}'
                  + (f' -> after exclusion right in {len(fin)}/{len(wr)} (frames {fin})' if wr else ''))
            if nm == 'ndc y-down' and ok:
                d = ok[0][0]
                print(f'{"":16s}     fitted decode: ax {d[1]:.1f} ay {d[2]:.1f} bx {d[3]:.2f} by {d[4]:.2f} (true 960 540 0 0)')
    print('\nB. only negative pairs (no camera motion the cells could explain), real raw at the cell: any decision is false')
    for k, ix in neg.items():
        if not len(ix):
            continue
        for nm in ('px', '-uv', '+ndc'):
            num, fn, want = conv(nm)
            dec = 0
            for s in range(a.sessions):
                order = rng.permutation(np.tile(ix, 4))
                d, _, _ = run(rec, order, num, fn, 1, rng)
                dec += d is not None
            print(f'  {k:7s} {nm:5s}: {dec}/{a.sessions} sessions decided ({4 * len(ix)} frames each)')
    print('\nC. real pairs with 30 % negative pairs mixed in (still / fade / cut), jitter on')
    for nm in ('-uv', '+ndc', 'px', 'half-res px'):
        num, fn, want = conv(nm)
        allneg = np.concatenate(list(neg.values()))
        res = []
        for s in range(a.sessions):
            st0 = rng.integers(0, len(real))
            order = list(np.roll(real, -st0))
            mixed = []
            for i in order:
                mixed.append(i)
                if rng.random() < 0.43:
                    mixed.append(rng.choice(allneg))
            d, nfr, _ = run(rec, np.array(mixed), num, fn, 1, rng)
            res.append((d, nfr))
        ok = sum(r[0] is not None and r[0][0] == want for r in res)
        wr = [r[0][0] for r in res if r[0] is not None and r[0][0] != want]
        fr = [r[1] for r in res if r[0] is not None and r[0][0] == want]
        print(f'  {nm:12s}: correct {ok}/{a.sessions}, wrong {wr}, frames median {np.median(fr) if fr else 0:.0f}')
    print('\nD. real frames, the candidate is NOT the velocity buffer (any decision is false)')
    for extra, label in (('raw_img', 'luma / chroma of B'),):
        dec = []
        for s in range(a.sessions):
            st0 = rng.integers(0, len(real))
            d, _, _ = run(rec, np.roll(real, -st0), 7, lambda m: m, 0, rng, extra=extra)
            dec.append(d)
        print(f'  {label}: {sum(d is not None for d in dec)}/{a.sessions} decided {[d[0] for d in dec if d is not None]}')
    # random raw (noise) with the same scale as uv
    dec = 0
    for s in range(a.sessions):
        g = G.GvFit(7)
        for i in np.roll(real, -rng.integers(0, len(real))):
            raw = rng.normal(0, .01, (64, 2)).astype(np.float32)
            if g.add(stats(rec, i, raw)) is not None:
                dec += 1
                break
    print(f'  random noise raw: {dec}/{a.sessions} decided')
    print('\nE. stale copy (the previous frame\'s vectors), -uv, jitter on')
    res = []
    for s in range(a.sessions):
        d, nfr, _ = run(rec, np.roll(real, -rng.integers(0, len(real))), 7, conv('-uv')[1], 1, rng, extra='raw_stale')
        res.append(d[0] if d else None)
    print(f'  decisions: {dict((k, res.count(k)) for k in set(res))}')


if __name__ == '__main__':
    main()
