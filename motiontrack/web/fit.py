"""Curve fitting, easing library, cubic-bezier solver, and stagger detection (P7)."""
import numpy as np
from scipy.optimize import least_squares


def _cubic_bezier_eval(t_norm, x1, y1, x2, y2):
    """Evaluate CSS cubic-bezier(x1, y1, x2, y2) at normalized times t_norm in [0, 1].

    Solves x(u) = t_norm for u in [0, 1] via Newton-Raphson + bisection fallback,
    then returns y(u).
    """
    t_norm = np.clip(np.asarray(t_norm, dtype=np.float64), 0.0, 1.0)
    # Bezier polynomial coefficients: B(u) = ((a*u + b)*u + c)*u
    cx = 3.0 * x1
    bx = 3.0 * (x2 - x1) - cx
    ax = 1.0 - cx - bx

    cy = 3.0 * y1
    by = 3.0 * (y2 - y1) - cy
    ay = 1.0 - cy - by

    u = t_norm.copy()
    for _ in range(8):
        x = ((ax * u + bx) * u + cx) * u - t_norm
        dx = (3.0 * ax * u + 2.0 * bx) * u + cx
        step = np.where(np.abs(dx) > 1e-9, x / np.where(np.abs(dx) > 1e-9, dx, 1.0), 0.0)
        u = np.clip(u - step, 0.0, 1.0)

    # Bisection safeguard for any point with residual > 1e-6
    x_res = ((ax * u + bx) * u + cx) * u - t_norm
    bad = np.abs(x_res) > 1e-6
    if np.any(bad):
        lo = np.zeros(bad.sum(), dtype=np.float64)
        hi = np.ones(bad.sum(), dtype=np.float64)
        tb = t_norm[bad]
        for _ in range(24):
            mid = 0.5 * (lo + hi)
            xm = ((ax * mid + bx) * mid + cx) * mid
            lo = np.where(xm < tb, mid, lo)
            hi = np.where(xm >= tb, mid, hi)
        u[bad] = 0.5 * (lo + hi)

    return ((ay * u + by) * u + cy) * u


def eval_easing(name, t_norm, bezier=None):
    """Evaluate a named GSAP/CSS easing or cubic-bezier at t_norm in [0, 1]."""
    p = np.clip(np.asarray(t_norm, dtype=np.float64), 0.0, 1.0)
    if name == 'linear':
        return p
    if name == 'power1.in':
        return p * p
    if name == 'power1.out':
        return 1.0 - (1.0 - p) ** 2
    if name == 'power1.inOut':
        return np.where(p < 0.5, 2.0 * p * p, 1.0 - ((-2.0 * p + 2.0) ** 2) / 2.0)
    if name == 'power2.in':
        return p ** 3
    if name == 'power2.out':
        return 1.0 - (1.0 - p) ** 3
    if name == 'power2.inOut':
        return np.where(p < 0.5, 4.0 * p ** 3, 1.0 - ((-2.0 * p + 2.0) ** 3) / 2.0)
    if name == 'power3.in':
        return p ** 4
    if name == 'power3.out':
        return 1.0 - (1.0 - p) ** 4
    if name == 'power3.inOut':
        return np.where(p < 0.5, 8.0 * p ** 4, 1.0 - ((-2.0 * p + 2.0) ** 4) / 2.0)
    if name == 'expo.out':
        return np.where(p >= 1.0, 1.0, 1.0 - np.power(2.0, -10.0 * p))
    if name == 'cubic-bezier' and bezier is not None:
        return _cubic_bezier_eval(p, *bezier)
    raise ValueError(f'Unknown easing: {name!r}')


# Ordered from simplest to most complex so the shortest/simplest program wins within tolerance
NAMED_EASINGS = [
    ('linear',       'none',         'linear'),
    ('power1.out',   'power1.out',   'cubic-bezier(0.25, 0.46, 0.45, 0.94)'),
    ('power1.in',    'power1.in',    'cubic-bezier(0.55, 0.085, 0.68, 0.53)'),
    ('power1.inOut', 'power1.inOut', 'cubic-bezier(0.455, 0.03, 0.515, 0.955)'),
    ('power2.out',   'power2.out',   'cubic-bezier(0.215, 0.61, 0.355, 1.0)'),
    ('power2.in',    'power2.in',    'cubic-bezier(0.55, 0.055, 0.675, 0.19)'),
    ('power2.inOut', 'power2.inOut', 'cubic-bezier(0.645, 0.045, 0.355, 1.0)'),
    ('power3.out',   'power3.out',   'cubic-bezier(0.165, 0.84, 0.44, 1.0)'),
    ('power3.in',    'power3.in',    'cubic-bezier(0.895, 0.03, 0.685, 0.22)'),
    ('power3.inOut', 'power3.inOut', 'cubic-bezier(0.77, 0.0, 0.175, 1.0)'),
    ('expo.out',     'expo.out',     'cubic-bezier(0.19, 1.0, 0.22, 1.0)'),
]


def _trim_active_span(times_ms, values, eps):
    """Find [i_start, i_end] indices of the active changing span, trimming static plateaus."""
    valid = np.isfinite(values)
    idx = np.nonzero(valid)[0]
    if len(idx) < 2:
        return None
    v = values[idx]
    span = float(np.max(v) - np.min(v))
    if span <= eps:
        return None

    v0 = v[0]
    v1 = v[-1]
    # Last index still at start value before motion begins
    moved_start = np.nonzero(np.abs(v - v0) > eps)[0]
    i0_loc = max(0, int(moved_start[0]) - 1) if len(moved_start) else 0
    # First index reaching end value where it stays static afterwards
    moved_end = np.nonzero(np.abs(v - v1) > eps)[0]
    i1_loc = min(len(idx) - 1, int(moved_end[-1]) + 1) if len(moved_end) else len(idx) - 1
    if i1_loc <= i0_loc:
        i0_loc, i1_loc = 0, len(idx) - 1
    return int(idx[i0_loc]), int(idx[i1_loc])


def fit_property_curve(times_ms, values, tol=0.25, force_bezier=False):
    """Fit a single 1D property curve (t_ms, y) to the simplest easing within `tol`.

    Returns None if the property is static, else a tween dict:
      {
        'delay_ms', 'duration_ms', 'from', 'to',
        'ease', 'gsap_ease', 'css_ease', 'bezier',
        'max_err', 'rmse'
      }
    """
    eps = max(tol * 0.1, 1e-4)
    span_idx = _trim_active_span(times_ms, values, eps)
    if span_idx is None:
        return None
    i0, i1 = span_idx
    t_seg = times_ms[i0:i1 + 1]
    y_seg = values[i0:i1 + 1]
    mask = np.isfinite(y_seg)
    t_seg, y_seg = t_seg[mask], y_seg[mask]
    if len(t_seg) < 2:
        return None

    t_start = float(t_seg[0])
    t_end = float(t_seg[-1])
    dur = max(t_end - t_start, 1e-6)
    y0 = float(y_seg[0])
    y1 = float(y_seg[-1])
    dy = y1 - y0
    if abs(dy) <= eps:
        return None

    t_norm = (t_seg - t_start) / dur

    best = None
    if not force_bezier:
        for name, gsap_name, css_name in NAMED_EASINGS:
            pred = y0 + dy * eval_easing(name, t_norm)
            err = np.abs(pred - y_seg)
            max_err = float(np.max(err))
            rmse = float(np.sqrt(np.mean(err ** 2)))
            cand = {
                'delay_ms': t_start,
                'duration_ms': dur,
                'from': y0,
                'to': y1,
                'ease': name,
                'gsap_ease': gsap_name,
                'css_ease': css_name,
                'bezier': None,
                'max_err': max_err,
                'rmse': rmse,
            }
            if max_err <= tol:
                return cand
            if best is None or rmse < best['rmse']:
                best = cand

    # Fit general cubic-bezier(x1, y1, x2, y2) with x1, x2 in [0, 1]
    def resid(params):
        x1, y1_p, x2, y2_p = params
        pred = y0 + dy * _cubic_bezier_eval(t_norm, x1, y1_p, x2, y2_p)
        return pred - y_seg

    opt = least_squares(
        resid,
        x0=[0.42, 0.0, 0.58, 1.0],
        bounds=([0.0, -0.5, 0.0, -0.5], [1.0, 1.5, 1.0, 1.5]),
        ftol=1e-10,
        xtol=1e-10,
    )
    bx1, by1, bx2, by2 = [float(v) for v in opt.x]
    pred = y0 + dy * _cubic_bezier_eval(t_norm, bx1, by1, bx2, by2)
    err = np.abs(pred - y_seg)
    bez_cand = {
        'delay_ms': t_start,
        'duration_ms': dur,
        'from': y0,
        'to': y1,
        'ease': 'cubic-bezier',
        'gsap_ease': f'cubic-bezier({bx1:.3f},{by1:.3f},{bx2:.3f},{by2:.3f})',
        'css_ease': f'cubic-bezier({bx1:.3f}, {by1:.3f}, {bx2:.3f}, {by2:.3f})',
        'bezier': [bx1, by1, bx2, by2],
        'max_err': float(np.max(err)),
        'rmse': float(np.sqrt(np.mean(err ** 2))),
    }
    if best is None or bez_cand['rmse'] < best['rmse']:
        return bez_cand
    return best


def fit_layers(measured, px_tol=0.25, opacity_tol=0.005, scale_tol=0.005, rot_tol=0.1, force_bezier=False):
    """Fit all animated properties across measured layers and detect sibling staggers.

    Returns a MotionProgram dict:
      {
        'fps', 'frame_count', 'duration_ms',
        'tweens': [ {'target', 'prop', ...tween_fields} ],
        'staggers': [ {'targets', 'prop', 'stagger_ms', 'delay_ms', 'duration_ms', ...} ]
      }
    """
    times_ms = measured['times_ms']
    manifest = measured['manifest']
    tols = {
        'tx': px_tol,
        'ty': px_tol,
        'scaleX': scale_tol,
        'scaleY': scale_tol,
        'rotation': rot_tol,
        'opacity': opacity_tol,
        'blur': px_tol,
    }

    tweens = []
    for lid, lay in measured['layers'].items():
        props = lay['props']
        for prop, tol in tols.items():
            fit = fit_property_curve(times_ms, props[prop], tol=tol, force_bezier=force_bezier)
            if fit is not None:
                tweens.append({'target': lid, 'prop': prop, **fit})

    # Detect staggers: group tweens with same (prop, ease, duration, from, to) and uniform delay step
    staggers = []
    groups = {}
    for tw in tweens:
        key = (
            tw['prop'],
            tw['ease'],
            round(tw['duration_ms'], 1),
            round(tw['from'], 2),
            round(tw['to'], 2),
        )
        groups.setdefault(key, []).append(tw)

    for key, items in groups.items():
        if len(items) < 2:
            continue
        items_sorted = sorted(items, key=lambda x: x['delay_ms'])
        delays = np.array([x['delay_ms'] for x in items_sorted], dtype=np.float64)
        diffs = np.diff(delays)
        if len(diffs) > 0 and diffs[0] > 1.0 and np.allclose(diffs, diffs[0], atol=2.0):
            staggers.append({
                'targets': [x['target'] for x in items_sorted],
                'prop': items_sorted[0]['prop'],
                'delay_ms': float(delays[0]),
                'stagger_ms': float(np.mean(diffs)),
                'duration_ms': float(items_sorted[0]['duration_ms']),
                'from': float(items_sorted[0]['from']),
                'to': float(items_sorted[0]['to']),
                'ease': items_sorted[0]['ease'],
                'gsap_ease': items_sorted[0]['gsap_ease'],
                'css_ease': items_sorted[0]['css_ease'],
                'bezier': items_sorted[0]['bezier'],
            })

    return {
        'fps': manifest['clock']['fps'],
        'frame_count': manifest['clock']['frame_count'],
        'duration_ms': float(times_ms[-1]) if len(times_ms) else 0.0,
        'tweens': tweens,
        'staggers': staggers,
    }
