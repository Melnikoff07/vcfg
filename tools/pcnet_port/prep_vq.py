"""Delta cache for the vq retrain: for every crop of E:/ngfg/work/pcnet/cache2 (read only, same burst / k / x0 / y0)
the inputs that change under vq.py: WA1 (u8, 3) and the f channels vA (2), zA, zAb1, zAb2, zAa1 (f16, 6).
Output: OUT/<burst>_d.npy u8 (n, 3, S, S), OUT/<burst>_df.npy f16 (n, 6, S, S).
Usage: prep_vq.py OUT_DIR [--limit N]"""
import json, sys, threading, queue, time
from pathlib import Path
import numpy as np
import torch
import vq
import os as _os
vq.VARIANT = _os.environ.get('PC_VARIANT', 'vq')
C = vq.C

CACHE2 = Path('E:/ngfg/work/pcnet/cache2')
S = 256


@torch.no_grad()
def main():
    C.low_priority()
    torch.set_num_threads(2)
    out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
    names = sorted(p.stem for p in CACHE2.glob('*.json'))
    if '--limit' in sys.argv:
        names = names[:int(sys.argv[sys.argv.index('--limit') + 1])]
    todo = [n for n in names if not (out / f'{n}_df.npy').exists()]
    q = queue.Queue(maxsize=2)

    def reader():
        for n in todo:
            try:
                q.put((n, C.load_burst(C.DUMPS / n)))
            except Exception as ex:      # noqa: BLE001
                print('read fail', n, ex, flush=True)
                q.put((n, None))
        q.put(None)
    threading.Thread(target=reader, daemon=True).start()
    t0, done = time.time(), 0
    while True:
        it = q.get()
        if it is None:
            break
        n, b = it
        if b is None:
            continue
        meta = json.loads((CACHE2 / f'{n}.json').read_text())
        g = C.to_gpu(b)
        per = {}
        U, Fh = [], []
        for m in meta:
            k = m['k']
            if k not in per:
                t = C.triplet(g, k)
                c, z, vA = vq.candidates(t)
                u8 = c[12:15].mul(255).add(.5).clamp(0, 255).byte()
                f16 = torch.cat((vA, z[1:2], z[4:7]), 0).half()
                per[k] = (u8, f16)
            u8, f16 = per[k]
            x0, y0 = m['x0'], m['y0']
            U.append(u8[:, y0:y0 + S, x0:x0 + S].cpu().numpy())
            Fh.append(f16[:, y0:y0 + S, x0:x0 + S].cpu().numpy())
        np.save(out / f'{n}_d.npy', np.stack(U))
        np.save(out / f'{n}_df.npy', np.stack(Fh))
        done += 1
        if done % 10 == 0:
            el = time.time() - t0
            print(f'{done}/{len(todo)} {el:.0f}s eta {el / done * (len(todo) - done):.0f}s', flush=True)
    print('done', flush=True)


if __name__ == '__main__':
    main()
