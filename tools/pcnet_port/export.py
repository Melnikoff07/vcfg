"""net.pt (pcnet model.Net2, no refine) -> classic/canvas/pcnet_weights.json (FP32 values as JSON numbers, exact).
Usage: export.py RUN_DIR [OUT_JSON]"""
import hashlib, json, sys
from pathlib import Path
import torch

HERE = Path(__file__).resolve().parent
OUT = HERE.parents[1] / 'classic' / 'canvas' / 'pcnet_weights.json'


def main():
    run = Path(sys.argv[1])
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else OUT
    blob = (run / 'net.pt').read_bytes()
    d = torch.load(run / 'net.pt', map_location='cpu', weights_only=False)
    a = d['args']
    assert a.get('v2') and a.get('nofull') and a.get('norefine') and a['c'] == 12 and a['ce'] == 16, a
    w = {k: v.float().tolist() for k, v in d['state'].items()}
    w['_meta'] = dict(variant=('vq2' if 'vq2' in str(run) else 'vq'), run=str(run), sha256=hashlib.sha256(blob).hexdigest(), args={k: v for k, v in a.items()},
                      params=sum(v.numel() for v in d['state'].values()))
    out.write_text(json.dumps(w, separators=(',', ':')) + '\n', newline='\n')
    print(out, w['_meta']['params'], w['_meta']['sha256'][:16])


if __name__ == '__main__':
    main()
