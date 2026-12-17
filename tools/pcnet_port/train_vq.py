"""The one vq retrain: m2q's recipe (pcnet train.py, args of runs/m2q: --v2 --nofull --norefine --ce 0.01, c 12, ce 16,
40000 iters, bs 12, lr 2e-3, seed 0) on cache2 with the vq inputs from the delta cache (prep_vq.py).
PC_ABPEN = mu > 0: + mu * mean over the crop of (w_A0 + w_B0) where both unwarped candidates are > 8/255 off the truth,
outside the minimap circle (core.HUD_C, HUD_R + 8; the minimap turns with the camera, there the A0 / B0 blend is the best
there is): the net may still take A0 / B0 where they are right (static HUD, static scene) but pays for them on moving
content (the silhouette copies of 75670726 on the console, fast thin objects).
PC_FAST = dir of prep_fast.py crops (final vq inputs, no delta): each batch sample is a fast crop with probability
PC_FAST_FRAC (default .4); PC_INIT = run dir to start from (its net.pt); PC_ITERS, PC_LR override the recipe's 40000 / 2e-3.
PC_RESUME=1: continue RUN_DIR from its net.pt (the iteration it saved; the optimizer state too when saved, else
fresh AdamW moments) with the same OneCycle schedule fast-forwarded.
PC_ZFEAT=1 (vq2 only): vq.NetCBZ, + the 7 depth features of vq.zfeat_cb.
Usage: train_vq.py DELTA_DIR RUN_DIR"""
import json, random, sys, time
from pathlib import Path
import numpy as np
import torch
import vq            # (puts pcnet on sys.path)
import core as C
import model as M
import train as T

DELTA, OUT = Path(sys.argv[1]), Path(sys.argv[2])
import os
VARIANT = os.environ.get('PC_VARIANT', 'vq')
ABPEN = float(os.environ.get('PC_ABPEN', '0'))
FAST = os.environ.get('PC_FAST', '')
FAST_FRAC = float(os.environ.get('PC_FAST_FRAC', '0.4')) if FAST else 0.0
INIT = os.environ.get('PC_INIT', '')
ZFEAT = os.environ.get('PC_ZFEAT', '') == '1'
ARGS = dict(tag=VARIANT, variant=VARIANT, abpen=ABPEN, iters=int(os.environ.get('PC_ITERS', '40000')), c=12, ce=16, rh=6,
            norefine=True, bs=12, lr=float(os.environ.get('PC_LR', '0.002')), seed=int(os.environ.get('PC_SEED', '0')),
            v2=True, nofull=True, lam=0.01, delta=str(DELTA), fast=FAST, fast_frac=FAST_FRAC, init=INIT, zfeat=ZFEAT)


class Pool(T.Pool):
    def load(self, n):
        u = np.load(T.CACHE / f'{n}.npy')
        f = np.load(T.CACHE / f'{n}_f.npy')
        d = np.load(DELTA / f'{n}_d.npy')
        df = np.load(DELTA / f'{n}_df.npy')
        u[:, 12:15] = d                       # WA1
        f[:, 2:4] = df[:, 0:2]                # vA
        f[:, 5] = df[:, 2]                    # zA
        f[:, 8:11] = df[:, 3:6]               # zAb1, zAb2, zAa1
        meta = json.loads((T.CACHE / f'{n}.json').read_text())
        ok = [i for i, m in enumerate(meta) if self.keep.get((n, m['k']), False)]
        return (u[ok], f[ok], [(meta[i]['x0'], meta[i]['y0']) for i in ok])

    def batch(self, bs):
        """T.Pool.batch + the crop corners (for the minimap mask)"""
        with self.lock:
            src = [x for x in self.items if len(x[0])]
            us, fs, xy = [], [], []
            for _ in range(bs):
                u, f, c = random.choice(src)
                j = random.randrange(len(u))
                us.append(u[j]); fs.append(f[j]); xy.append(c[j])
        self.want.set()
        return np.stack(us), np.stack(fs), xy


class FastPool(Pool):
    """prep_fast.py crops: already the vq inputs; kept = every crop (prep_fast filtered the triplets)"""
    def load(self, n):
        u = np.load(Path(FAST) / f'{n}.npy')
        f = np.load(Path(FAST) / f'{n}_f.npy')
        meta = json.loads((Path(FAST) / f'{n}.json').read_text())
        return (u, f, [(m['x0'], m['y0']) for m in meta])


def mixed_batch(pool, fpool, bs):
    """bs samples, each from the fast pool with probability FAST_FRAC"""
    nf = sum(random.random() < FAST_FRAC for _ in range(bs)) if fpool else 0
    parts = [p.batch(n) for p, n in ((pool, bs - nf), (fpool, nf)) if n]
    return (np.concatenate([p[0] for p in parts]), np.concatenate([p[1] for p in parts]),
            [xy for p in parts for xy in p[2]])


def hud_mask(xy, s, flip):
    """(bs, 1, s, s) minimap circle (+8 px) of the crops, flipped with them"""
    yy, xx = torch.meshgrid(torch.arange(s, device=C.DEV), torch.arange(s, device=C.DEV), indexing='ij')
    m = torch.stack([((xx + x0 - C.HUD_C[0]) ** 2 + (yy + y0 - C.HUD_C[1]) ** 2 <= (C.HUD_R + 8) ** 2) for x0, y0 in xy])
    m = torch.where(flip[:, None, None], m.flip(-1), m)
    return m[:, None].float()


def main():
    a = ARGS
    T.V2 = True
    T.CACHE = T.ROOT / 'cache2'
    C.low_priority()
    torch.set_num_threads(2)
    random.seed(a['seed']); torch.manual_seed(a['seed'])
    OUT.mkdir(parents=True, exist_ok=True)
    logf = open(OUT / 'train.log', 'a')

    def log(s):
        print(s, flush=True); logf.write(s + '\n'); logf.flush()
    keep = T.keep_table()
    names = sorted({b for (b, k), v in keep.items() if v and (T.CACHE / f'{b}.npy').exists()})
    log(f'{a} train bursts {len(names)} kept triplets {sum(keep.values())}')
    pool = Pool(names, keep)
    fpool = None
    if FAST:
        fnames = sorted(p.stem for p in Path(FAST).glob('*.json'))
        import filt
        vb = {b for (b, k) in filt.decide(val=True)}
        assert not (set(fnames) & vb) and not (set(names) & vb), 'val burst in the train crops'
        fpool = FastPool(fnames, {})
        log(f'fast crops: bursts {len(fnames)} frac {FAST_FRAC}')
    net = ((vq.NetCBZ if ZFEAT else vq.NetCB) if VARIANT == 'vq2' else M.Net2)(a['c'], a['ce'], a['rh'], not a['norefine']).to(C.DEV)
    log(f'cost {json.dumps(net.cost())}')
    if INIT:
        net.load_state_dict(torch.load(Path(INIT) / 'net.pt', weights_only=False)['state'])
        log(f'init from {INIT}')
    opt = torch.optim.AdamW(net.parameters(), a['lr'], weight_decay=1e-4)
    sch = torch.optim.lr_scheduler.OneCycleLR(opt, a['lr'], total_steps=a['iters'], pct_start=.05)
    start = 0
    if os.environ.get('PC_RESUME') == '1' and (OUT / 'net.pt').exists():
        d = torch.load(OUT / 'net.pt', weights_only=False)
        net.load_state_dict(d['state'])
        start = d.get('it', -1) + 1
        if start <= 0:          # older saves: the last 'it N' of the log
            start = max(int(l.split()[1]) for l in (OUT / 'train.log').read_text().splitlines() if l.startswith('it ')) + 1
        if 'opt' in d:
            opt.load_state_dict(d['opt'])
        for _ in range(start):
            sch.step()
        random.seed(a['seed'] + start); torch.manual_seed(a['seed'] + start)
        log(f'resume at it {start} (optimizer state {"loaded" if "opt" in d else "fresh"})')
    t0, acc = time.time(), []
    for it in range(start, a['iters']):
        u, f, xy = mixed_batch(pool, fpool, a['bs'])
        flip = torch.rand(a['bs'], device=C.DEV) < .5
        c, g, f, hl = T.to_dev(u, f, flip)
        c = torch.cat((c[:, :27], c[:, 21:27], c[:, 33:36]), 1)
        hl = torch.cat((hl[:, 0:1], hl[:, 0:1], hl[:, 2:3]), 1)
        o, w = net(c, f, hl)
        wt = T.edge_weight(f)
        err = torch.sqrt((o - g) ** 2 + 1e-6).mean(1, keepdim=True)
        loss = (err * wt).mean() / wt.mean()
        nc = c.shape[1] // 3
        good = torch.cat([((c[:, 3 * k:3 * k + 3] - g).abs().mean(1, keepdim=True) < 8 / 255) for k in range(nc)], 1).float()
        sel = (wt > 1).float() * (good.amax(1, keepdim=True))
        ce = -torch.log((w * good).sum(1, keepdim=True) + 1e-4)
        loss = loss + a['lam'] * (ce * sel).sum() / sel.sum().clamp_min(1)
        if ABPEN > 0:
            bad = 1 - torch.maximum(good[:, M.I_A0:M.I_A0 + 1], good[:, M.I_B0:M.I_B0 + 1])
            pen = (w[:, M.I_A0:M.I_A0 + 1] + w[:, M.I_B0:M.I_B0 + 1]) * bad * (1 - hud_mask(xy, c.shape[-1], flip))
            loss = loss + ABPEN * pen.mean()
        opt.zero_grad(set_to_none=True); loss.backward()
        torch.nn.utils.clip_grad_norm_(net.parameters(), 1.0)
        opt.step(); sch.step()
        acc.append(loss.item())
        if it % 1000 == 0 or it == a['iters'] - 1:
            log(f'it {it} loss*255 {np.mean(acc) * 255:.3f} {time.time() - t0:.0f}s wmean '
                + ' '.join(f'{x:.2f}' for x in w.mean((0, 2, 3)).tolist()))
            acc = []
            torch.save(dict(state=net.state_dict(), args=a, it=it, opt=opt.state_dict()), OUT / 'net.pt')
    torch.save(dict(state=net.state_dict(), args=a), OUT / 'net.pt')
    log('done')


if __name__ == '__main__':
    main()
