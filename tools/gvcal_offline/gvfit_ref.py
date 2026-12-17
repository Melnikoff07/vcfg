"""Python reference of classic/source/gvfit.c (same constants, same order of operations; float64 here, float / double
in C). tools/tests/test_gvfit.py compares the two on the same inputs."""
import numpy as np

CELLS = 64
FR = 32                  # frames kept (ring)
FMAX = 160.0             # |own flow| limit (display px)
RAWMAX = 1e6
E0_MIN = 0.02            # cell moves on the check grid (canvas_mv_check / gvw_moving use the same 0.02)
EOWN_K = 0.5             # own flow explains the cell: eown <= 0.5 e0
MIN_CELLS = 8            # usable cells for an informative frame
MIN_FRAMES = 4           # informative frames before a decision
MIN_PTS = 120            # inliers on x before a decision
R2_MIN = 0.80
STD_MIN = 2.0            # flow spread of the inliers (display px) for an axis to be determined
SLOPE_TOL = 0.15         # |a_fit / a_hyp - 1|
PRED_TOL = 3.0           # |prediction difference at the mean raw| (display px)
STABLE = 2               # the same answer on this many informative frames in a row
STABLE_FIT = 4           # ... for a 'fit' decode (no usual encoding near)
SLOPE_TOL_Y = 0.35       # y slope tolerance when x matches and the y line is weaker
FIT_R2 = 0.90            # both axes for a 'fit' decode
FREE_FIT = False         # a free 'fit' decode is off (review R-GC1): only the named decodes snap


def hyps(num, W=1920.0, H=1080.0):
    """the walk list of gvw_hyps (gvwide.c) + px scaled by 2 / 0.5 (render scale): name, ax, ay, bx, by, listed"""
    h = []
    if num == 7:
        h += [('px', 1, 1, 0, 0, 1), ('uv', W, H, 0, 0, 1), ('-px', -1, -1, 0, 0, 1), ('-uv', -W, -H, 0, 0, 1),
              ('-ndc', -.5 * W, -.5 * H, 0, 0, 1), ('+ndc', .5 * W, -.5 * H, 0, 0, 1),
              ('px*2', 2, 2, 0, 0, 0), ('-px*2', -2, -2, 0, 0, 0), ('px/2', .5, .5, 0, 0, 0), ('-px/2', -.5, -.5, 0, 0, 0)]
    elif num == 1:
        h += [('uv', W, H, 0, 0, 1), ('-uv', -W, -H, 0, 0, 1), ('ndc', .5 * W, -.5 * H, 0, 0, 1),
              ('-ndc', -.5 * W, -.5 * H, 0, 0, 1)]
    elif num == 0:
        h += [('u-uv', 2 * W, 2 * H, -W, -H, 1), ('u-uv-', -2 * W, -2 * H, W, H, 1)]
    return h


def usable(st):
    """st: (64, 12) = gmv_stats blocks {ev, e0, mag, m}, {fx, fy, rx, ry}, {eown, 0, 0, 0} -> bool (64,)"""
    e0, fx, fy, rx, ry, eo = st[:, 1], st[:, 4], st[:, 5], st[:, 6], st[:, 7], st[:, 8]
    ok = np.isfinite(fx) & np.isfinite(fy) & np.isfinite(rx) & np.isfinite(ry) & np.isfinite(e0) & np.isfinite(eo)
    with np.errstate(invalid='ignore'):
        ok &= (np.abs(fx) <= FMAX) & (np.abs(fy) <= FMAX) & (np.abs(rx) <= RAWMAX) & (np.abs(ry) <= RAWMAX)
        ok &= (e0 >= E0_MIN) & (eo <= EOWN_K * e0)
    return ok


def robust_fit(r, f):
    """flow = a raw + b, trimmed least squares; returns a, b, r2, n_in, std_f, mean_r"""
    n = len(r)
    if n < 2:
        return 0, 0, 0, 0, 0, 0
    medr = np.sort(r)[n // 2]
    dev = np.abs(r - medr)
    mad = np.sort(dev)[n // 2]
    p95 = np.sort(dev)[(n * 19) // 20]
    rscale = max(1.4826 * mad, p95)
    keep = dev <= 10 * rscale + 1e-5 * abs(medr) + 1e-6
    a = b = 0.0
    for it in range(4):
        rr, ff = r[keep], f[keep]
        if len(rr) < 2:
            return 0, 0, 0, 0, 0, 0
        mr, mf = rr.mean(), ff.mean()
        vr = ((rr - mr) ** 2).mean(); vf = ((ff - mf) ** 2).mean(); cv = ((rr - mr) * (ff - mf)).mean()
        if vr <= 1e-12 * (1 + mr * mr):
            a, b = 0.0, mf
        else:
            a = cv / vr; b = mf - a * mr
        if it == 3:
            break
        e = np.abs(f - (a * r + b))
        ek = np.sort(e[keep])
        thr = max(3 * 1.4826 * ek[len(ek) // 2], 1.0)
        keep = (e <= thr) & (dev <= 10 * rscale + 1e-5 * abs(medr) + 1e-6)
    rr, ff = r[keep], f[keep]
    mr, mf = rr.mean(), ff.mean()
    vr = ((rr - mr) ** 2).mean(); vf = ((ff - mf) ** 2).mean(); cv = ((rr - mr) * (ff - mf)).mean()
    r2 = cv * cv / (vr * vf) if vr > 1e-12 * (1 + mr * mr) and vf > 1e-9 else 0.0
    return a, b, r2, int(keep.sum()), float(np.sqrt(vf)), mr


class GvFit:
    def __init__(self, num=7, W=1920.0, H=1080.0):
        self.h = hyps(num, W, H)
        self.pts = []            # per stored frame: (k, 4) rx ry fx fy
        self.frames = self.inf = 0
        self.last = None; self.stable = 0
        self.decided = None
        self.excluded = set()    # decodes that failed the canvas check (not proposed again)
        self.res = None

    def add(self, st):
        """one frame of gmv_stats; returns the decision (name, ax, ay, bx, by) once, else None"""
        self.frames += 1
        ok = usable(st)
        if ok.sum() < MIN_CELLS:
            return None
        self.inf += 1
        self.pts.append(st[ok][:, [6, 7, 4, 5]].astype(np.float64))
        if len(self.pts) > FR:
            self.pts.pop(0)
        if self.decided is not None:
            return None
        d = self.evaluate()
        if d is not None and self.last is not None and d[0] == self.last[0]:
            self.stable += 1
        else:
            self.stable = 1 if d is not None else 0
        self.last = d
        if d is not None and self.stable >= (STABLE_FIT if d[0] == 'fit' else STABLE):
            self.decided = d
            return d
        return None

    def evaluate(self):
        if self.inf < MIN_FRAMES:
            return None
        P = np.concatenate(self.pts)
        fx = robust_fit(P[:, 0], P[:, 2])
        fy = robust_fit(P[:, 1], P[:, 3])
        self.res = (fx, fy)
        if fx[3] < MIN_PTS:
            return None
        detx = fx[2] >= R2_MIN and fx[4] >= STD_MIN and fx[3] * 2 >= len(P)
        dety = fy[2] >= R2_MIN and fy[4] >= STD_MIN and fy[3] * 2 >= len(P)
        if not detx or fx[0] == 0:
            return None
        if fy[0] == 0:
            dety = False

        def match(ax_fit, b_fit, mr, ah, bh, tol=SLOPE_TOL):
            if ah == 0:
                return False
            q = ax_fit / ah
            return abs(q - 1) <= tol and abs((ax_fit - ah) * mr + (b_fit - bh)) <= PRED_TOL
        # x matches over every decode (an excluded one is not replaced by a 'fit' of the same numbers)
        mx = [h for h in self.h if match(fx[0], fx[1], fx[5], h[1], h[3])]
        ok = lambda h: h[0] not in self.excluded
        if dety:
            m = [h for h in mx if match(fy[0], fy[1], fy[5], h[2], h[4])]
            if m:
                m = [h for h in m if ok(h)]
                return m[0][:5] if m else None
            m = [h for h in mx if match(fy[0], fy[1], fy[5], h[2], h[4], SLOPE_TOL_Y)]
            if len(m) == 1:
                return m[0][:5] if ok(m[0]) else None
            if not FREE_FIT or 'fit' in self.excluded or fx[2] < FIT_R2 or fy[2] < FIT_R2 or fy[3] < MIN_PTS:
                return None
            return ('fit', fx[0], fy[0], fx[1], fy[1])
        # y not determined: only a unique x match
        if len(mx) == 1 and ok(mx[0]):
            return mx[0][:5]
        return None
