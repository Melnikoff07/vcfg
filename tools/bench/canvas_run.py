"""Canvas net (own-flow path, no game vectors / depth) over a benchmark clip, on the CPU.

Usage: python -I tools/bench/canvas_run.py <clip_dir> [--out DIR] [--work DIR] [--build DIR] [--weights FILE]
                                           [--tier full|lite|cheap] [--upto PASS] [--qmax 1023]
  clip_dir: NNNN_a.png, NNNN_gt.png, NNNN_b.png, 1920x1080 (metrics.py layout); out: <clip>/canvas, NNNN_mid.png (RGB16)

The real emitted kernels (classic/canvas/build.py: ir/*.ll + manifest.json + weights.fp16) are lowered to x86 by
tools/canvas_equiv (cpuir.py + rt.c) and dispatched in the tier's order up to its output pass (full: screen_gather;
lite / cheap: tr_gather_fast; --upto stops at another pass, the mid is then whatever that pass left). Without --build
the canvas is built into <work>/build with SHIPPED_FLAGS (the flags behind classic/source/canvas_plan.h; the generated
plan is compared with it). Compilation and the dispatches run in the vcfg-llvm22 image through canvas_docker.sh (lock,
4 CPUs, 6 GB); PNG IO stays on the host.

Every triplet is a cold start: table flags {reset 0, cold 1} (encode_0 runs, no HUD/stationary history), persistent
buffers zeroed, depth / game vector passes gated off (zero zflags / gflags). The mid is stored as FP32 and quantised
to --qmax codes (the scanout format) before the PNG.
"""
import argparse
import ctypes
import filecmp
import json
import os
import pathlib
import subprocess
import sys
import time

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CANVAS = ROOT / 'classic/canvas'
WEIGHTS = pathlib.Path('/home/pavel/Desktop/ps/logs/canvas-weights/weights.fp16')
# classic/source/canvas_plan.h: CV_STEADY_ANCHOR 1, CV_EDGE_HISTORY 1, CV_DEPTH_FG 1, CV_MV_FG 1, CV_PC 1 (+ C2 / tiers),
# CV_LOWBIT 0, CV_INT8W 0; widths of review23 thin-mid (REPORT_GVCAL.txt)
SHIPPED_FLAGS = ('--thin-mid', '--stationary', '--edge-history', '--depth-fg', '--mv-fg', '--pcnet')
W, H = 1920, 1080
OUT_PASS = {'full': 'screen_gather', 'lite': 'tr_gather_fast', 'cheap': 'tr_gather_fast'}

# T# slots (emit.TEXTURES byte offsets) of the pool buffers: buffer, width, height, pitch, rt.c kind
# (canvas_live.h: canvas_float_texture formats 14 = RGBA32F -> 1, 12 = RGBA16F -> 2, 4 = R32F -> 3; non-lowbit build)
POOL_TEXTURES = {
    'flow': ('flowtex', 256, 128, 256, 1),
    'mask': ('masktex', 256, 128, 256, 3),
    'hud': ('protect4', 480, 270, 512, 2),
    'a4': ('a4', 480, 270, 480, 2),
    'b4': ('b4', 480, 270, 480, 2),
    'ga4': ('ga4', 480, 270, 480, 2),
    'gb4': ('gb4', 480, 270, 480, 2),
    'corrected': ('corrected_flow', 480, 270, 480, 1),
    'edge_guide': ('edge_guide4', 480, 270, 480, 2),
    'zero': ('zero_weight', 480, 270, 480, 3),
}
PERSISTENT = ('reset_flag', 'previous_static4', 'still_history4', 'zero_evidence4', 'encode_0_3_float')


def canvas_modules():
    sys.path.insert(0, str(CANVAS))
    sys.path.insert(0, str(ROOT / 'tools/canvas_equiv'))
    import emit
    import tiers
    import equiv
    return emit, tiers, equiv


def tier_order(tiers, steps, tier, upto):
    names = [s['name'] for s in steps]
    if tier == 'full':
        order = list(range(names.index('retain_b') + 1))
    else:
        order = list((tiers.lite_order if tier == 'lite' else tiers.cheap_order)(steps))
    stop = upto or OUT_PASS[tier]
    if stop not in [names[i] for i in order]:
        raise SystemExit(f'{stop} is not in the {tier} order')
    last = max(k for k, i in enumerate(order) if names[i] == stop)
    return order[:last + 1]


def inner(args):
    """runs in the image: raw RGBA16 A/B in, raw RGBA16 mid out"""
    emit, tiers, equiv = canvas_modules()
    equiv.BUFFER_BASE = emit.BUFFER_BASE
    man = json.loads((args.build / 'manifest.json').read_text())
    order = tier_order(tiers, man['steps'], args.tier, args.upto)
    g = equiv.Graph(args.build, args.work / 'cpu', order=order)
    steps = man['steps']
    pool = g.pool.ctypes.data
    mid = np.zeros((H, W, 4), np.float32)
    g.lib.rt_set_texture(emit.TEXTURES['mid'] // 32, mid.ctypes.data, W, H, W, 1)
    for slot, (buf, w, h, pitch, kind) in POOL_TEXTURES.items():
        if buf in g.buffers:
            g.lib.rt_set_texture(emit.TEXTURES[slot] // 32, pool + g.buffers[buf]['offset'], w, h, pitch, kind)
    for slot in emit.TEXTURES:
        g.table[emit.TEXTURES[slot] // 4] = emit.TEXTURES[slot] // 32
    g.table[emit.FLAGS // 4:emit.FLAGS // 4 + 4] = [0, 1, 0, 0]
    otable = next((s['otable'] for s in steps if 'otable' in s), None)
    if otable is not None:
        g.table[otable // 4:otable // 4 + 32] = 0
        if args.tier != 'full':
            g.table[otable // 4:otable // 4 + 4] = [1 if args.tier == 'lite' else 2, 0, 0, 0]
            for j, (_, off, size, _) in enumerate(tiers.TR_VBUF_SPEC):
                if off + size > g.pool_bytes:
                    raise SystemExit(f'TR buffer {j} outside the CPU pool')
                g.table[(otable + 16 + 16 * j) // 4:(otable + 32 + 16 * j) // 4] = [off, 0, size, 0x27FAC]
    nan = ctypes.c_uint64.in_dll(g.lib, 'g_nan_stores')
    report = []
    for name in args.pairs:
        t0 = time.time()
        fa, fb = (np.fromfile(args.work / f'{name}_{p}.rgba', dtype='<u2').reshape(H, W, 4) for p in 'ab')
        g.frames(fa, fb)
        g.lib.rt_set_texture(emit.TEXTURES['history'] // 32, g.frame[1].ctypes.data, W, H, W, 0)
        g.pool[:g.man['work_bytes']] = 0xFF                                  # NaN poison, weights kept
        for b in PERSISTENT:
            if b in g.buffers:
                g.zero(b)
        mid[:] = np.nan
        n0 = nan.value
        for i in order:
            g.run(steps[i])
        reset = g.view('reset_flag').view('<f4').tolist()
        written = np.isfinite(mid[..., :3]).all(-1)
        q = np.rint(np.clip(np.nan_to_num(mid[..., :3], nan=0.0), 0, 1) * args.qmax) / args.qmax
        out = np.empty((H, W, 3), np.uint16)
        out[:] = np.rint(q * 65535)
        out.tofile(args.work / f'{name}_mid.rgb16')
        r = dict(name=name, reset=reset, unwritten=int((~written).sum()), nan_stores=int(nan.value - n0),
                 seconds=round(time.time() - t0, 1))
        report.append(r)
        print(json.dumps(r), flush=True)
    (args.work / 'inner.json').write_text(json.dumps(report, indent=1))


def docker(rw, ro, cmd):
    subprocess.run([str(HERE / 'canvas_docker.sh'), *map(str, rw), *(f'ro:{d}' for d in ro), '--', *map(str, cmd)],
                   check=True)


def build(out, weights):
    if (out / 'manifest.json').exists():
        return
    docker([out], [weights.parent], ['python3', CANVAS / 'build.py', '--weights', weights, '--out', out, *SHIPPED_FLAGS])
    plan = out / 'canvas_plan.h'
    ship = ROOT / 'classic/source/canvas_plan.h'
    same = plan.exists() and filecmp.cmp(plan, ship, shallow=False)
    print(f'canvas_plan.h {"matches" if same else "DIFFERS FROM"} {ship}', flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('clip', type=pathlib.Path, nargs='?')
    ap.add_argument('--out', type=pathlib.Path)
    ap.add_argument('--work', type=pathlib.Path, help='scratch (raw frames, kernels); default <out>/.work')
    ap.add_argument('--build', type=pathlib.Path, help='build.py output; default <work>/build (built if missing)')
    ap.add_argument('--weights', type=pathlib.Path, default=WEIGHTS)
    ap.add_argument('--tier', choices=tuple(OUT_PASS), default='full')
    ap.add_argument('--upto', help='last pass to dispatch (default: the tier output pass)')
    ap.add_argument('--qmax', type=float, default=1023.0, help='scanout code range of the mid (1023 / 255)')
    ap.add_argument('--only', help='comma-separated triplet names (NNNN)')
    ap.add_argument('--inner', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('--pairs', nargs='*', help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.inner:
        return inner(args)
    sys.path.insert(0, str(HERE))
    from metrics import triplets
    from pngio import load_rgb, save16
    out = (args.out or args.clip / 'canvas').resolve()
    work = (args.work or out / '.work').resolve()
    bdir = (args.build or work / 'build').resolve()
    work.mkdir(parents=True, exist_ok=True)
    if args.build is None:
        build(bdir, args.weights.resolve())
    only = set(args.only.split(',')) if args.only else None
    names = []
    for name, pa, _, pb in triplets(args.clip):
        if only and name not in only:
            continue
        for p, part in ((pa, 'a'), (pb, 'b')):
            x = load_rgb(p)
            if x.shape != (H, W, 3):
                raise SystemExit(f'{p}: {x.shape[1]}x{x.shape[0]}, the canvas kernels need {W}x{H}')
            rgba = np.full((H, W, 4), 65535, '<u2')
            rgba[..., :3] = np.rint(x * 65535)
            rgba.tofile(work / f'{name}_{part}.rgba')
        names.append(name)
    if not names:
        raise SystemExit(f'no triplets in {args.clip}')
    cmd = ['python3', '-B', HERE / 'canvas_run.py', '--inner', '--work', work, '--build', bdir, '--tier', args.tier,
           '--qmax', args.qmax, *(['--upto', args.upto] if args.upto else []), '--pairs', *names]
    docker([work, bdir] if not str(bdir).startswith(str(work)) else [work], [], cmd)
    out.mkdir(parents=True, exist_ok=True)
    for name in names:
        raw = np.fromfile(work / f'{name}_mid.rgb16', dtype='<u2').reshape(H, W, 3)
        save16(out / f'{name}_mid.png', raw.astype(np.uint16))
        os.remove(work / f'{name}_mid.rgb16')
    print(f'{len(names)} frames -> {out}')
    for r in json.loads((work / 'inner.json').read_text()):
        if r['reset'][0] != 0 or r['unwritten'] or r['nan_stores']:
            print(f"WARNING {r['name']}: reset_flag {r['reset']} (non-zero: cut / pause, the mid is B), "
                  f"{r['unwritten']} unwritten px, {r['nan_stores']} NaN stores")


if __name__ == '__main__':
    main()
