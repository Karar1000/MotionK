"""Evaluate MotionK spec easings and key curves (docs/MOTION_SPEC.md).

Everything is vectorised over time and needs only numpy. The same definitions are used to check a fitted curve
against its measured samples (rule 3: every simplification states its error), so they are written to match the
programs that play them: CSS cubic-bezier / steps / linear(), GSAP's named eases, physical springs.
"""
import math
import numpy as np

WIDTH = {'scalar': 1, 'vec2': 2, 'vec3': 3, 'vec4': 4, 'quat': 4, 'color': 3, 'mat3': 9, 'mat4': 16,
         'bool': 1, 'enum': 1}


class NotEvaluable(ValueError):
    """A reserved representation (e.g. `noise` in v1.0) that cannot be evaluated."""


# ---------------------------------------------------------------- easings: progress x in [0,1] -> y
def cubic_bezier(p, x):
    """CSS cubic-bezier(x1, y1, x2, y2) at progress x (solves x(u) = x, then returns y(u))."""
    x1, y1, x2, y2 = (float(v) for v in p)
    x = np.clip(np.asarray(x, np.float64), 0.0, 1.0)
    cx, bx = 3 * x1, 3 * (x2 - x1) - 3 * x1
    ax = 1 - cx - bx
    cy, by = 3 * y1, 3 * (y2 - y1) - 3 * y1
    ay = 1 - cy - by
    bx_ = lambda u: ((ax * u + bx) * u + cx) * u
    u = x.copy()
    for _ in range(8):                                   # Newton
        d = (3 * ax * u + 2 * bx) * u + cx
        ok = np.abs(d) > 1e-12
        u = np.where(ok, u - (bx_(u) - x) / np.where(ok, d, 1.0), u)
    lo, hi = np.zeros_like(x), np.ones_like(x)           # bisection polish (guaranteed for x-monotone curves)
    u = np.clip(u, 0.0, 1.0)
    for _ in range(40):
        bad = np.abs(bx_(u) - x) > 1e-12
        if not bad.any():
            break
        m = 0.5 * (lo + hi)
        gt = bx_(m) > x
        hi = np.where(bad & gt, m, hi)
        lo = np.where(bad & ~gt, m, lo)
        u = np.where(bad, 0.5 * (lo + hi), u)
    return ((ay * u + by) * u + cy) * u


def steps(n, position, x):
    """CSS steps(n, position), per CSS Easing Functions Level 1."""
    x = np.asarray(x, np.float64)
    pos = {'start': 'jump-start', 'end': 'jump-end'}.get(position or 'jump-end', position or 'jump-end')
    step = np.floor(x * n)
    if pos in ('jump-start', 'jump-both'):
        step = step + 1
    jumps = {'jump-start': n, 'jump-end': n, 'jump-none': n - 1, 'jump-both': n + 1}[pos]
    step = np.where((x >= 0) & (step < 0), 0, step)
    step = np.where((x <= 1) & (step > jumps), jumps, step)
    return step / jumps


def points(pts, x):
    """CSS linear(<points>): piecewise linear through [x, y] points."""
    pts = np.asarray(pts, np.float64)
    return np.interp(np.asarray(x, np.float64), pts[:, 0], pts[:, 1])


def spring_params(e):
    """(omega0, zeta, v0) of a spring easing. The perceptual form (duration, bounce) is defined as:
    mass 1, omega0 = 2 pi / duration, zeta = 1 - bounce (bounce >= 0) or 1 / (1 + bounce) (bounce < 0)."""
    if 'stiffness' in e:
        m = float(e.get('mass', 1.0)); k = float(e['stiffness']); c = float(e.get('damping', 0.0))
        w0 = math.sqrt(k / m)
        zeta = c / (2.0 * math.sqrt(k * m))
    else:
        w0 = 2.0 * math.pi / float(e['duration'])
        b = float(e.get('bounce', 0.0))
        zeta = 1.0 - b if b >= 0 else 1.0 / (1.0 + b)
    return w0, zeta, float(e.get('velocity', 0.0))


def spring(e, t):
    """Progress (0 -> 1, may overshoot) of a spring released at rest offset 1 from its target, after t seconds.
    `velocity` is the initial progress velocity in 1/s (towards the target is positive)."""
    w0, z, v0 = spring_params(e)
    t = np.maximum(np.asarray(t, np.float64), 0.0)
    if z < 1.0 - 1e-9:
        wd = w0 * math.sqrt(1.0 - z * z)
        x = np.exp(-z * w0 * t) * (np.cos(wd * t) + ((z * w0 - v0) / wd) * np.sin(wd * t))
    elif z <= 1.0 + 1e-9:
        x = np.exp(-w0 * t) * (1.0 + (w0 - v0) * t)
    else:
        s = math.sqrt(z * z - 1.0)
        r1, r2 = -w0 * (z - s), -w0 * (z + s)
        a = (-v0 - r2) / (r1 - r2)
        x = a * np.exp(r1 * t) + (1.0 - a) * np.exp(r2 * t)
    return 1.0 - x


def _gsap(name, p):
    """GSAP 3 named eases (exact formulas)."""
    base, _, kind = name.partition('.')
    kind = kind or 'out'
    alias = {'quad': 'power1', 'cubic': 'power2', 'quart': 'power3', 'quint': 'power4', 'strong': 'power4'}
    base = alias.get(base, base)
    if base in ('none', 'linear'):
        return p
    if base.startswith('power') and base[5:].isdigit():
        n = int(base[5:]) + 1
        f_in = lambda q: q ** n
    elif base == 'expo':
        f_in = lambda q: np.where(q > 0, np.power(2.0, 10.0 * (q - 1.0)), 0.0)
    elif base == 'sine':
        f_in = lambda q: np.where(q >= 1, 1.0, 1.0 - np.cos(q * math.pi / 2))
    elif base == 'circ':
        f_in = lambda q: 1.0 - np.sqrt(np.clip(1.0 - q * q, 0.0, None))
    elif base == 'back':
        s = 1.70158
        f_in = lambda q: q * q * ((s + 1) * q - s)
    else:
        raise KeyError(name)
    if kind == 'in':
        return f_in(p)
    if kind == 'out':
        return 1.0 - f_in(1.0 - p)
    if kind == 'inOut':
        return np.where(p < 0.5, f_in(2 * p) / 2, 1.0 - f_in((1.0 - p) * 2) / 2)
    raise KeyError(name)


def resolve(e, tokens=None):
    """Follow a "{group.name}" token reference to its easing object (W3C Design Tokens alias syntax)."""
    seen = 0
    while isinstance(e, str):
        if not (e.startswith('{') and e.endswith('}')) or tokens is None:
            raise KeyError(f'unresolvable easing reference {e!r}')
        node = tokens
        for part in e[1:-1].split('.'):
            node = node[part]
        val = node.get('$value', node)
        e = {'type': 'cubic-bezier', 'p': val} if isinstance(val, list) else val
        seen += 1
        if seen > 16:
            raise KeyError('token reference cycle')
    return e


def ease(e, x, tokens=None, duration=None):
    """Evaluate an easing object at progress x in [0, 1]. Springs need the segment `duration` (s) because their
    shape is defined in seconds, not progress."""
    e = resolve(e, tokens)
    x = np.clip(np.asarray(x, np.float64), 0.0, 1.0)
    t = e['type']
    if t == 'linear':
        return x
    if t == 'cubic-bezier':
        return cubic_bezier(e['p'], x)
    if t == 'steps':
        return steps(int(e['n']), e.get('position'), x)
    if t == 'points':
        return points(e['points'], x)
    if t == 'spring':
        if duration is None:
            raise ValueError('a spring easing needs the segment duration')
        return spring(e, x * duration)
    if t == 'named':
        if e.get('family', 'gsap') == 'gsap':
            try:
                return _gsap(e['name'], x)
            except KeyError:
                pass
        return ease(e['approx'], x, tokens, duration)
    raise NotEvaluable(f'easing type {t!r}')


# ---------------------------------------------------------------- key curves
def _slerp(q0, q1, u):
    q0 = np.asarray(q0, np.float64); q1 = np.asarray(q1, np.float64)
    d = float(q0 @ q1)
    if d < 0:
        q1, d = -q1, -d
    u = np.asarray(u, np.float64)[:, None]
    if d > 0.9995:
        q = q0 + u * (q1 - q0)
    else:
        th = math.acos(min(d, 1.0))
        q = (np.sin((1 - u) * th) * q0 + np.sin(u * th) * q1) / math.sin(th)
    return q / np.linalg.norm(q, axis=1, keepdims=True)


def eval_keys(keys, t, vtype='scalar', tokens=None):
    """Evaluate a key curve at times t (s). Returns (n,) for scalars, (n, width) otherwise.
    Before the first key the first value holds; after the last key the last value holds."""
    t = np.atleast_1d(np.asarray(t, np.float64))
    w = WIDTH.get(vtype, 1)
    kt = np.array([k['t'] for k in keys], np.float64)
    kv = np.array([np.atleast_1d(np.asarray(k['v'], np.float64)) for k in keys])      # (K, w)
    out = np.empty((len(t), kv.shape[1]))
    seg = np.clip(np.searchsorted(kt, t, side='right') - 1, -1, len(kt) - 1)
    out[seg < 0] = kv[0]
    out[seg == len(kt) - 1] = kv[-1]
    for i in range(len(kt) - 1):
        m = seg == i
        if not m.any():
            continue
        k0, k1 = keys[i], keys[i + 1]
        t0, t1 = kt[i], kt[i + 1]
        h = t1 - t0
        x = (t[m] - t0) / h if h > 0 else np.ones(m.sum())
        v0, v1 = kv[i], kv[i + 1]
        mode = k0.get('interp', 'linear')
        if mode == 'constant':
            out[m] = v0
        elif mode == 'linear':
            out[m] = v0 + x[:, None] * (v1 - v0)
        elif mode == 'slerp':
            out[m] = _slerp(v0, v1, x)
        elif mode in ('easing', 'spring'):
            e = k0.get('easing') if mode == 'easing' else (k0.get('easing') or k0.get('spring'))
            y = ease(e, x, tokens, duration=h)
            out[m] = v0 + y[:, None] * (v1 - v0)
        elif mode == 'bezier':
            # handles are [dt, dv...] offsets in time x value space; default = straight thirds
            o = k0.get('out') or [h / 3, *((v1 - v0) / 3)]
            n = k1.get('in') or [-h / 3, *(-(v1 - v0) / 3)]
            p1t, p2t = t0 + o[0], t1 + n[0]
            p1v = v0 + np.asarray(o[1:], np.float64)
            p2v = v1 + np.asarray(n[1:], np.float64)
            # x-monotone in time: solve t(u) = t with the CSS solver on normalised time
            u = cubic_bezier_u((p1t - t0) / h, (p2t - t0) / h, x)
            b0, b1, b2, b3 = (1 - u) ** 3, 3 * u * (1 - u) ** 2, 3 * u * u * (1 - u), u ** 3
            out[m] = b0[:, None] * v0 + b1[:, None] * p1v + b2[:, None] * p2v + b3[:, None] * v1
        elif mode == 'noise':
            raise NotEvaluable('`noise` keys are reserved in v1.0')
        else:
            raise NotEvaluable(f'interp {mode!r}')
    return out[:, 0] if w == 1 and out.shape[1] == 1 else out


def cubic_bezier_u(x1, x2, x):
    """Bezier parameter u where the normalised time component (0, x1, x2, 1) equals x."""
    x = np.clip(np.asarray(x, np.float64), 0.0, 1.0)
    cx, bx = 3 * x1, 3 * (x2 - x1) - 3 * x1
    ax = 1 - cx - bx
    f = lambda u: ((ax * u + bx) * u + cx) * u
    lo, hi = np.zeros_like(x), np.ones_like(x)
    u = x.copy()
    for _ in range(60):
        gt = f(u) > x
        hi = np.where(gt, u, hi)
        lo = np.where(gt, lo, u)
        u = 0.5 * (lo + hi)
    return u
