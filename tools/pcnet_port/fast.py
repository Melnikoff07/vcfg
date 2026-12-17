"""Fast triplets from the same 60 fps PC bursts: A = bb[k-m], B = bb[k+m], truth bb[k] (m = 2: twice the speed of
core.triplet, the middle is a real frame). Vectors are chained the way core.compose builds the 33 ms ones from two
16.7 ms fields (nearest fetch of the earlier field at the displaced point), only over 2m fields:
  vB (B -> A):          mv[k+m], mv[k+m-1], ..., mv[k-m+1]
  vA (A -> frame k-3m): mv[k-m], ..., mv[k-3m+1]      (A's own vector over the same span, as the console's A history)
m = 2 needs mv[k-5] -> k in (5, 6) in a 9-frame burst; m = 3 would need k >= 8 and k <= 5 (impossible, vA too long).
Depth: zB = z[k+m], zA = z[k-m]; mvG = mv[k] (the truth's own 16.7 ms field, regions / edges only)."""
import torch
import vq            # noqa: F401  (puts pcnet on sys.path)
import core as C

KS = {2: (5, 6)}


def chain(g, frames):
    """frames: field indices, latest first -> displacement over all of them (core.compose iterated)"""
    x, y = C.grid()
    v = g['mv'][frames[0]].clone()
    for j in frames[1:]:
        v = v + C.fetch(g['mv'][j], x + v[0], y + v[1], 'nearest')
    return v


def triplet(g, k, m=2):
    A, B, G = g['bb'][k - m], g['bb'][k + m], g['bb'][k]
    vB = chain(g, list(range(k + m, k - m, -1)))
    vA = chain(g, list(range(k - m, k - 3 * m, -1)))
    return dict(A=A, B=B, G=G, vB=vB, vA=vA, zB=g['z'][k + m], zA=g['z'][k - m], zG=g['z'][k], mvG=g['mv'][k], k=k,
                m=m)


def dt_ok(dt, k, m=2):
    return all(14 <= dt[j] <= 20 for j in range(max(0, k - 3 * m + 1), min(len(dt), k + m + 1)))
