"""Curves from per-frame samples: key reduction (Hermite keys) and easing fits.

reduce_keys    : fewest keys whose cubic Hermite interpolation stays within tol of the samples
                 (keys carry value + slope, i.e. what Houdini/After Effects/GSAP bezier keys hold)
fit_cubic_bezier_easing : CSS-style cubic-bezier(x1, y1, x2, y2) for a monotone segment
"""
import numpy as np


def _slopes(t, y):
    s = np.gradient(y, t)
    return s


def hermite(t, k_t, k_y, k_s):
    """Evaluate a cubic Hermite curve through keys (k_t, k_y, k_s) at times t."""
    t = np.asarray(t, float)
    i = np.clip(np.searchsorted(k_t, t, side='right') - 1, 0, len(k_t) - 2)
    t0, t1 = k_t[i], k_t[i + 1]
    h = t1 - t0
    u = (t - t0) / h
    h00 = 2 * u ** 3 - 3 * u ** 2 + 1
    h10 = u ** 3 - 2 * u ** 2 + u
    h01 = -2 * u ** 3 + 3 * u ** 2
    h11 = u ** 3 - u ** 2
    return h00 * k_y[i] + h10 * h * k_s[i] + h01 * k_y[i + 1] + h11 * h * k_s[i + 1]


def reduce_keys(t, y, tol, max_keys=None):
    """Greedy: start with the end keys, insert the sample of largest error until within tol.
    Slopes come from the samples (central differences). Returns dict(frames, values, slopes, max_err)."""
    t = np.asarray(t, float); y = np.asarray(y, float)
    s = _slopes(t, y)
    keys = [0, len(t) - 1]
    while True:
        k = np.array(sorted(keys))
        yi = hermite(t, t[k], y[k], s[k])
        err = np.abs(yi - y)
        j = int(np.argmax(err))
        if err[j] <= tol or (max_keys and len(keys) >= max_keys) or j in keys:
            break
        keys.append(j)
    k = np.array(sorted(keys))
    return dict(frames=t[k].tolist(), values=y[k].tolist(), slopes=s[k].tolist(), max_err=float(err.max()))


def fit_cubic_bezier_easing(x, y, iters=200):
    """Fit CSS cubic-bezier(x1,y1,x2,y2) to a normalised segment: x, y in [0,1] (x = time).
    Returns (x1, y1, x2, y2), rms error."""
    from scipy.optimize import least_squares

    def bez(p, tt):
        x1, y1, x2, y2 = p
        bx = 3 * (1 - tt) ** 2 * tt * x1 + 3 * (1 - tt) * tt ** 2 * x2 + tt ** 3
        by = 3 * (1 - tt) ** 2 * tt * y1 + 3 * (1 - tt) * tt ** 2 * y2 + tt ** 3
        return bx, by

    tt = np.linspace(0, 1, 400)

    def res(p):
        bx, by = bez(p, tt)
        return np.interp(x, bx, by) - y

    best = None
    for p0 in ([0.25, 0.1, 0.25, 1.0], [0.42, 0.0, 0.58, 1.0], [0.0, 0.0, 0.58, 1.0], [0.42, 0.0, 1.0, 1.0]):
        r = least_squares(res, p0, bounds=([0, -2, 0, -2], [1, 3, 1, 3]), max_nfev=iters)
        if best is None or r.cost < best.cost:
            best = r
    return tuple(best.x), float(np.sqrt(np.mean(best.fun ** 2)))
