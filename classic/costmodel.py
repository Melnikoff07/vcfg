"""ms of a pass on the base PS4 from the compiler's numbers: t = px/1e6 * (a*ALU + b*fetches) + c*max(0, code_KB - 32) * waves/1000 (code over the
I-cache), fitted on console_run3 (non-negative), leave-one-out error printed, then the candidate. Usage: costmodel.py <stats run3> <stats candidate>
Stats = output of asm_stats.py. Full-res passes have their own fetch coefficient: their texels overlap in the cache."""
import re, sys
import numpy as np


def nnls(A, y):
    """Least squares with coefficients >= 0: the most negative one leaves until none is."""
    idx = list(range(A.shape[1]))
    while True:
        c = np.zeros(A.shape[1])
        if not idx:
            return c, 0
        c[idx] = np.linalg.lstsq(A[:, idx], y, rcond=None)[0]
        if c.min() >= 0:
            return c, 0
        idx.remove(int(c.argmin()))


W, H = 1920, 1088


def px(n):
    if n.startswith(("blend", "ctx")):
        return (W // 2) * (H // 2) if n == "ctx" else W * 1080
    m = re.match(r"[a-z]+(\d+)", n)
    if m and int(m.group(1)) in (4, 8, 16):
        return (W // int(m.group(1))) * (H // int(m.group(1)))
    return (W // 4) * (H // 4)      # variants are at 1/4


def read(p):
    out = {}
    for l in open(p):
        m = re.match(r"(\w+)\s+(-?[0-9.]+) \|\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)", l)
        if m:
            n = m.group(1)
            out[n] = dict(ms=float(m.group(2)), code=int(m.group(3)), fetch=int(m.group(6)), store=int(m.group(7)), alu=int(m.group(9)))
    return out


def feat(n, r):
    p = px(n) / 1e6
    full = n.startswith(("blend", "ctx"))
    return [p * r["alu"], 0 if full else p * r["fetch"], p * r["fetch"] if full else 0, max(0, r["code"] / 1024 - 32) * px(n) / 64 / 1000]


run3 = {n: r for n, r in read(sys.argv[1]).items() if r["ms"] >= 0 and not n.startswith("v")}
# the search chunks without their own timing are logged under the last chunk of the pass: leave out of the fit
names = [n for n in run3 if not n.startswith(("sad", "box", "down8", "down16", "warp"))]
# 18 CU x 64 lanes / 4 cycles... at 800 MHz = 921 G instructions/s: the ALU term cannot be cheaper, the fit is not free to say so
ALU = 1 / 921.6
A = np.array([feat(n, run3[n]) for n in names])
y = np.array([run3[n]["ms"] for n in names])
y0 = y - ALU * A[:, 0]
A0 = A[:, 1:]
coef = np.r_[ALU, nnls(A0, y0)[0]]
print("coef: ms per 1e6 px x ALU", coef[0].round(5), " x conv fetch", coef[1].round(5), " x full-res fetch", coef[2].round(5), " x code KB over 32 per 1000 waves", coef[3].round(5))
print(f"{'pass':8s} {'real':>6s} {'fit':>6s} {'leave-one-out':>13s}")
loo = []
for i, n in enumerate(names):
    keep = [j for j in range(len(names)) if j != i]
    c = np.r_[ALU, nnls(A0[keep], y0[keep])[0]]
    p = float(A[i] @ c)
    loo.append(p - y[i])
    print(f"{n:8s} {y[i]:6.3f} {float(A[i] @ coef):6.3f} {p:13.3f}")
print(f"leave-one-out: mean abs error {np.mean(np.abs(loo)):.3f} ms, sum of errors {np.sum(loo):+.3f} over {y.sum():.2f} ms")
cand = read(sys.argv[2])
same = {k: run3[k]["ms"] for k in run3 if k.startswith(("sad", "box", "warp", "down"))}
tot, fixed = 0.0, 0.0
print("candidate:")
for n, r in cand.items():
    if n.startswith("v") or n.startswith(("sad", "box", "warp", "down")):
        continue
    t = float(np.array(feat(n, r)) @ coef)
    tot += t
    print(f"  {n:8s} {t:6.3f}   code {r['code'] / 1024:5.1f} KB, fetch {r['fetch']}, alu {r['alu']}")
fixed = sum(v for k, v in same.items())
print(f"nets {tot:.2f} + pyramid, warps, search as measured {fixed:.2f} = {tot + fixed:.2f} ms")
