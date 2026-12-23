"""Follow one thing (or everything) in a picture and say exactly how it moves: where, how large, how turned, how visible, with which easing.

The thing is taken from one moment as a small picture and laid over every other frame until it fits, to a fraction of a pixel.
Brightness is part of the fit, so a thing that fades keeps being followed and its opacity comes out too.
"""
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np
from PIL import Image, ImageDraw
from scipy.optimize import least_squares

from .look import crop_of
from .study import _font, ground


class Thing:
    def __init__(self, f, box):
        x0, y0, x1, y1 = box
        self.c = np.array([(x0 + x1 - 1) / 2, (y0 + y1 - 1) / 2])
        self.size = (x1 - x0, y1 - y0)
        pad = 3
        X0, Y0, X1, Y1 = max(0, x0 - pad), max(0, y0 - pad), min(f.shape[1], x1 + pad), min(f.shape[0], y1 + pad)
        t = f[Y0:Y1, X0:X1].astype(np.float32)
        ring = np.concatenate([t[:2].reshape(-1, 3), t[-2:].reshape(-1, 3), t[:, :2].reshape(-1, 3), t[:, -2:].reshape(-1, 3)])
        self.bg = np.median(ring, 0)
        self.even = float((np.abs(ring - self.bg).max(1) < 16).mean())
        far = np.abs(t - self.bg).sum(-1)
        ys, xs = np.mgrid[Y0:Y1, X0:X1].astype(np.float32)
        # colour as one number: along the direction in which the thing differs most from its ground
        d = (t - self.bg)[far > .3 * far.max()].mean(0) if far.max() > 20 else np.array([.3, .59, .11])
        self.dir = d / max(1e-6, np.linalg.norm(d)) if np.linalg.norm(d) > 12 else np.array([.577, .577, .577])
        self.levels = []
        for s in (4., 1.5, 0.):                                       # from soft to sharp
            g = cv2.GaussianBlur(t, (0, 0), s) if s else t
            v = g @ self.dir.astype(np.float32)
            gy, gx = np.gradient(v)
            w = np.hypot(gx, gy)
            keep = np.flatnonzero(w.ravel() > .06 * w.max()) if w.max() > 0 else np.arange(v.size)
            if len(keep) > 2200:
                keep = keep[np.linspace(0, len(keep) - 1, 2200).astype(int)]
            wide = np.linspace(0, v.size - 1, min(v.size, 500)).astype(int)
            keep = np.unique(np.concatenate([keep, wide]))
            self.levels.append((s, v.ravel()[keep], (xs.ravel()[keep] - self.c[0]), (ys.ravel()[keep] - self.c[1])))
        self.v0 = self.levels[-1][1]
        self.con = float(self.v0.std()) or 1.

    def gain(self, planes, p):
        """How visible it is, judged softly: a smeared edge is no fading."""
        I, _, _, ox, oy = planes[0]
        _, v, X, Y = self.levels[0]
        s, c, n = np.exp(p[2]), np.cos(p[3]), np.sin(p[3])
        mx, my = (p[0] + s * (c * X - n * Y) - ox).astype(np.float32), (p[1] + s * (n * X + c * Y) - oy).astype(np.float32)
        ok = (mx > 0) & (my > 0) & (mx < I.shape[1] - 1) & (my < I.shape[0] - 1)
        if ok.sum() < 20:
            return np.nan
        a, t = cv2.remap(I, mx[None], my[None], cv2.INTER_LINEAR)[0][ok], v[ok]
        t = t - t.mean()
        return float(t @ (a - a.mean()) / max(1e-6, t @ t))

    def fit(self, planes, p, lv=0, steps=12):
        """Gauss-Newton from pose p = (x, y, log scale, turn in radians). Returns pose, gain, how well it agrees (-1..1), share that is in the picture."""
        p = np.array(p, float)
        for L in range(lv, 3):
            I, Gx, Gy, ox, oy = planes[L]
            _, v, X, Y = self.levels[L]
            h, w = I.shape
            for _ in range(steps):
                s, c, n = np.exp(p[2]), np.cos(p[3]), np.sin(p[3])
                U, W = s * (c * X - n * Y), s * (n * X + c * Y)
                mx, my = (p[0] + U - ox).astype(np.float32), (p[1] + W - oy).astype(np.float32)
                ok = (mx > 0) & (my > 0) & (mx < w - 1) & (my < h - 1)
                if ok.sum() < 40:
                    return p, 0., -1., 0.
                g = lambda A: cv2.remap(A, mx[None], my[None], cv2.INTER_LINEAR)[0][ok]
                a, gx, gy = g(I), g(Gx), g(Gy)
                t = v[ok]
                tm = t.mean()
                t0, a0 = t - tm, a - a.mean()
                tt = float(t0 @ t0) + 1e-6
                gain = float(t0 @ a0) / tt
                r = a0 - gain * t0
                J = np.stack([gx, gy, gx * U[ok] + gy * W[ok], -gx * W[ok] + gy * U[ok]], 1)
                J -= J.mean(0)
                J -= t0[:, None] * ((t0 @ J) / tt)                      # what brightness alone can explain is not movement
                q = np.abs(r)
                k = 1 / (1 + (r / (2.5 * float(np.partition(q, len(q) // 2)[len(q) // 2]) + 1.5)) ** 2)
                Jk = J * k[:, None]
                H = Jk.T @ J
                H[range(4), range(4)] = H.diagonal() * 1.001 + 1e-6
                d = -np.linalg.solve(H.astype(float), (Jk.T @ r).astype(float))
                d[:2] = np.clip(d[:2], -12, 12)
                d[2:] = np.clip(d[2:], -.12, .12)
                p += d
                if np.abs(d[:2]).max() < (.01 if L == 2 else .05) and np.abs(d[2:]).max() < (1e-4 if L == 2 else 5e-4):
                    break
        ncc = float((t0 @ a0) / max(1e-6, np.linalg.norm(t0) * np.linalg.norm(a0)))
        return p, gain, ncc, float(ok.mean())


def planes_of(f, dir_, at=None):
    """The picture as one number per pixel, at three softnesses, with its slopes. `at` = (x0, y0, x1, y1): only that part."""
    x0, y0, x1, y1 = (0, 0, f.shape[1], f.shape[0]) if at is None else (max(0, int(at[0])), max(0, int(at[1])), min(f.shape[1], int(at[2])), min(f.shape[0], int(at[3])))
    if x1 - x0 < 8 or y1 - y0 < 8:
        x0, y0, x1, y1 = 0, 0, f.shape[1], f.shape[0]
    out = []
    v = f[y0:y1, x0:x1].astype(np.float32) @ dir_.astype(np.float32)
    for s in (4., 1.5, 0.):
        g = cv2.GaussianBlur(v, (0, 0), s) if s else v
        out.append((g, cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3, scale=.125), cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3, scale=.125), x0, y0))
    return out


def track(V, i0, box, least=.62, fps=30):
    """Frames x (x, y, scale, turn, opacity, agreement); nan where it is not there."""
    th = Thing(V[i0], box)
    n = len(V)
    R = np.full((n, 6), np.nan)
    R[i0] = [*th.c, 1, 0, 1, 1]
    tmpl = th.levels[1]

    def search(P, p):
        """Look for it anywhere near: for a jump that is too far to slide over."""
        k = 4
        I = cv2.resize(P[1][0], None, fx=1 / k, fy=1 / k, interpolation=cv2.INTER_AREA)
        s = np.exp(p[2])
        w, h = max(6, int(th.size[0] * s / k)), max(6, int(th.size[1] * s / k))
        src = cv2.resize(planes_of(V[i0], th.dir)[1][0][max(0, box[1]):box[3], max(0, box[0]):box[2]], (w, h), interpolation=cv2.INTER_AREA)
        if h >= I.shape[0] or w >= I.shape[1]:
            return None
        m = cv2.matchTemplate(I, src, cv2.TM_CCOEFF_NORMED)
        _, _, _, q = cv2.minMaxLoc(m)
        return [(q[0] + w / 2) * k - .5, (q[1] + h / 2) * k - .5, p[2], p[3]]

    def walk(order):
        p, v, bad, fast = np.array([*th.c, 0., 0.]), np.zeros(4), 0, False
        for i in order:
            half = .5 * np.hypot(*th.size) * np.exp(p[2]) + 24 + np.abs(v[:2]).max()
            ends = np.stack([p[:2], p[:2] + v[:2]])
            P = planes_of(V[i], th.dir, (*(ends.min(0) - half), *(ends.max(0) + half)))
            best = None
            for g in (p + v, p):
                q = th.fit(P, g, 1 if np.abs(v[:2]).max() < 4 else 0)
                if best is None or q[2] > best[2]:
                    best = q
                if best[2] > .93:
                    break
            if best[2] < .8:
                P = planes_of(V[i], th.dir)
                for g in (th.fit(P, p + v, 0, 25), *([th.fit(P, z, 0, 20)] if (z := search(P, p)) else [])):
                    if g[2] > best[2] + .02:
                        best = g
            q, gain, ncc, seen = best
            if ncc < (least if bad < 3 else .85) or gain < .04 or seen < .3 or abs(q[2] - p[2]) > .9:
                bad += 1
                if bad == 1:
                    fast = np.hypot(*v[:2]) > .06 * min(th.size) * np.exp(p[2]) or np.hypot(*v[:2]) > 8
                if bad > (max(3, round(.22 * fps)) if fast else 2):         # a fast thing may be a smear for a while; a slow one that is not there is gone
                    break
                v *= .8
                continue
            v = (q - p) if not bad else (q - p) / (bad + 1)
            p, bad = q, 0
            R[i] = [q[0], q[1], np.exp(q[2]), np.degrees(q[3]), th.gain(P, q), ncc]
    walk(range(i0 + 1, n))
    walk(range(i0 - 1, -1, -1))
    R[:, 4] /= th.gain(planes_of(V[i0], th.dir), (*th.c, 0, 0)) or 1
    # a few frames somewhere else and back again is a mistake, not a movement
    ok = np.flatnonzero(~np.isnan(R[:, 0]))
    if len(ok) > 9:
        for c in (0, 1):
            m = np.median(np.lib.stride_tricks.sliding_window_view(np.pad(R[ok, c], 4, 'edge'), 9), 1)
            R[ok[np.abs(R[ok, c] - m) > max(12, .4 * min(th.size))]] = np.nan
    return R, th


# ---------------------------------------------------------------- what the curve is
def _spring(u, d, w):
    m = w * np.sqrt(max(1e-6, 1 - d * d))
    return 1 - np.exp(-d * w * u) * (np.cos(m * u) + d * w / m * np.sin(m * u))


NAMES = {'linear': (0, 0, 1, 1), 'ease': (.25, .1, .25, 1), 'ease-in': (.42, 0, 1, 1), 'ease-out': (0, 0, .58, 1), 'ease-in-out': (.42, 0, .58, 1), 'out-cubic': (.215, .61, .355, 1), 'out-expo': (.16, 1, .3, 1), 'out-quint': (.22, 1, .36, 1), 'in-out-cubic': (.65, 0, .35, 1), 'in-out-quart': (.76, 0, .24, 1), 'in-cubic': (.32, 0, .67, 0), 'in-expo': (.7, 0, .84, 0)}


_U = np.linspace(0, 1, 401)
_B = np.stack([3 * (1 - _U) ** 2 * _U, 3 * (1 - _U) * _U ** 2, _U ** 3])


def bez(x, x1, y1, x2, y2):
    return np.interp(x, _B[0] * x1 + _B[1] * x2 + _B[2], _B[0] * y1 + _B[1] * y2 + _B[2])


def ease_of(t, y, tol):
    """The movement between two rests as one easing with its own start and length: a cubic-bezier, or a spring when it goes past its goal. None when nothing simple fits."""
    if len(t) < 5:
        return None
    a, z, L = float(y[0]), float(y[-1]), float(t[-1] - t[0])
    span = z - a
    if abs(span) < 1e-9:
        return None
    dt = L / (len(t) - 1)

    def f(p):
        return p[6] + (p[7] - p[6]) * bez(np.clip((t - t[0] - p[0]) / p[1], 0, 1), *p[2:6]) - y
    w = .35 * abs(span)
    lo, hi = [-3 * dt, .3 * L, 0, -.3, 0, -.3, a - w, z - w], [.5 * L, 1.6 * L, 1, 1.4, 1, 1.4, a + w, z + w]
    best = min((least_squares(f, [min(dt, .4 * L), L - dt, *q, a, z], bounds=(lo, hi), x_scale=[L, L, 1, 1, 1, 1, abs(span), abs(span)], max_nfev=60) for q in ((.3, .1, .4, .95), (.2, .7, .3, .98), (.6, .05, .7, .4))), key=lambda r: r.cost)
    q, e = best.x, float(np.abs(best.fun).max())
    out = {'from': float(q[6]), 'to': float(q[7]), 'start': float(t[0] + q[0]), 'seconds': float(q[1]), 'ease': 'cubic-bezier(' + ', '.join(f'{v:.2f}' for v in q[2:6]) + ')', 'error': e}
    for n, b in NAMES.items():                                          # a well-known one that is as good says more
        g = lambda k: k[2] + (k[3] - k[2]) * bez(np.clip((t - t[0] - k[0]) / k[1], 0, 1), *map(float, b)) - y
        k = least_squares(g, [np.clip(q[0], -2.9 * dt, .49 * L), np.clip(q[1], .31 * L, 1.59 * L), a, z], bounds=([lo[0], lo[1], lo[6], lo[7]], [hi[0], hi[1], hi[6], hi[7]]), x_scale=[L, L, abs(span), abs(span)], max_nfev=40)
        d = float(np.abs(k.fun).max())
        if d < max(e * 1.25, .6 * tol, .004 * abs(span)):
            out, e = {'from': float(k.x[2]), 'to': float(k.x[3]), 'start': float(t[0] + k.x[0]), 'seconds': float(k.x[1]), 'ease': f'{n} = cubic-bezier({", ".join(format(v, "g") for v in b)})' if n != 'linear' else n, 'error': d}, min(e, d)
    past = (y - z).max() if span > 0 else (z - y).max()
    if abs(span) > 6 * tol and past > max(2 * tol, .015 * abs(span)) and len(t) > 8:
        u = t - t[0]
        g = lambda p: a + (p[2] - a) * np.where(u > p[3], _spring(np.maximum(0, u - p[3]), p[0], p[1]), 0) - y
        k = min((least_squares(g, [d, w, z, .01], bounds=([.05, 2, -np.inf, -.05], [.99, 80, np.inf, .2])) for d in (.3, .6) for w in (8, 18, 35)), key=lambda r: r.cost)
        e = float(np.abs(k.fun).max())
        if e < .8 * out['error']:
            out = {'from': a, 'to': float(k.x[2]), 'start': float(t[0] + k.x[3]), 'seconds': L, 'ease': f'spring, stiffness {k.x[1] ** 2:.0f}, damping {2 * k.x[0] * k.x[1]:.1f}, mass 1 (damping ratio {k.x[0]:.2f})', 'error': e}
    return out


def moves(T, R, size, k=1.):
    """Per channel the stretches in which it moves, each with its easing."""
    ok = ~np.isnan(R[:, 0])
    if ok.sum() < 3:
        return []
    out, t = [], T[ok]
    dt = float(np.median(np.diff(t)))
    for name, c, tol, rest in (('x', 0, .6, 6.), ('y', 1, .6, 6.), ('scale', 2, .006, .05), ('turn', 3, .35, 3.), ('opacity', 4, .03, .3)):
        y, t = R[ok, c], T[ok]
        if c >= 2:                                                     # a smear is paler and longer than the thing itself: that is neither fading nor growing
            f = np.hypot(np.gradient(R[ok, 0]), np.gradient(R[ok, 1])) < (.035 if c == 4 else .08) * min(size) * k
            y, t = y[f], t[f]
        if len(y) < 4:
            continue
        y = np.concatenate([y[:1], np.median(np.stack([y[:-2], y[1:-1], y[2:]]), 0), y[-1:]]) if c >= 2 else y
        s = np.convolve(np.pad(y, 1, 'edge'), [.25, .5, .25], 'valid') if len(y) > 4 else y
        v = np.abs(np.gradient(s, t))
        go = v > max(rest, .025 * v.max())
        for q in np.flatnonzero(~go):                                  # a short pause inside a move is no pause
            if go[max(0, q - 3):q].any() and go[q + 1:q + 4].any():
                go[q] = True
        i = 0
        while i < len(go):
            if not go[i]:
                i += 1
                continue
            j = i
            while j < len(go) and go[j]:
                j += 1
            a, b = max(0, i - 3), min(len(y), j + 3)
            if b - a >= 3 and np.ptp(y[a:b]) > (6 if name == 'opacity' else 3) * tol:
                q = ease_of(t[a:b], y[a:b], tol)
                if b - a < 5 and abs(y[b - 1] - y[a]) < 3 * tol:
                    i = j
                    continue
                top = a + int(np.argmax(np.abs(y[a:b] - y[a])))
                m = {'what': name, 'back': [float(y[top]), float(t[top])] if abs(y[b - 1] - y[a]) < .35 * np.ptp(y[a:b]) else None, 'from': float(y[a]), 'to': float(y[b - 1]), 'start': float(t[a]), 'seconds': float(t[b - 1] - t[a]), 'ease': None, 'peak_speed': float(v[a:b].max())}
                if q and q['error'] < max(3 * tol, .03 * np.ptp(y[a:b])):
                    m.update(q)
                    m['peak_speed'] = float(v[a:b].max())
                m['cut_short'] = bool(a == 0 or b == len(y)) and bool(v[0 if a == 0 else -1] > rest)
                if m['cut_short'] and m['ease'] and m['ease'].startswith('cubic'):
                    m['ease'] = None                                    # half a move has no easing of its own
                out.append(m)
            i = j
    return sorted(out, key=lambda m: m['start'])


def parts(f, most=12, gap=.006):
    """Things that stand apart on an even ground: their boxes, largest first."""
    g, even = ground(f)
    if even < .5:
        return []
    h, w = f.shape[:2]
    m = (np.abs(f.astype(np.int16) - g).max(-1) > 22).astype(np.uint8)
    k = max(3, int(gap * w) | 1)
    n, _, st, _ = cv2.connectedComponentsWithStats(cv2.dilate(m, np.ones((k, k), np.uint8)))
    B = []
    for x, y, a, b, c in st[1:]:
        if a > 1.5 * k and b > 1.5 * k and a * b > 5e-4 * w * h and not (a > .97 * w and b > .97 * h):
            B.append((x + k // 2, y + k // 2, x + a - k // 2, y + b - k // 2, c))
    B.sort(key=lambda q: -(q[2] - q[0]) * (q[3] - q[1]))
    out = []
    for q in B:                                                         # what lies inside something larger moves with it
        if not any(o[0] <= q[0] and o[1] <= q[1] and o[2] >= q[2] and o[3] >= q[3] for o in out):
            out.append(tuple(int(v) for v in q[:4]))
    return out[:most]


COL = ['#ff3b30', '#34c759', '#0a84ff', '#ff9f0a', '#bf5af2', '#64d2ff', '#ffd60a', '#ff375f', '#30d158', '#5e5ce6', '#ac8e68', '#00c7be']


def board(V, T, found, k):
    """Eight moments with everything that was followed outlined, over the curves of each."""
    n = len(V)
    seen = np.flatnonzero(np.any([~np.isnan(R[:, 0]) for R, _ in found], 0))
    a, z = (seen[0], seen[-1]) if len(seen) else (0, n - 1)
    idx = np.unique(np.linspace(a, z, 8).round().astype(int))
    w = 500
    h = round(w * V.shape[1] / V.shape[2])
    rows = 2
    ch = 190
    im = Image.new('RGB', (4 * w + 12, rows * (h + 4) + 5 * (ch // 2 + 6) + 8), '#1b1b1d')
    d0 = ImageDraw.Draw(im)
    f, fs = _font(18), _font(13)
    for q, i in enumerate(idx):
        p = Image.fromarray(V[i]).resize((w, h), Image.LANCZOS)
        d = ImageDraw.Draw(p)
        for c, (R, th) in enumerate(found):
            if np.isnan(R[i, 0]):
                continue
            s, r = R[i, 2] / 2 * w / V.shape[2], np.radians(R[i, 3])
            P = [((R[i, 0] + .5) * w / V.shape[2] + s * (x * np.cos(r) - y * np.sin(r)), (R[i, 1] + .5) * w / V.shape[2] + s * (x * np.sin(r) + y * np.cos(r))) for x, y in ((-th.size[0], -th.size[1]), (th.size[0], -th.size[1]), (th.size[0], th.size[1]), (-th.size[0], th.size[1]))]
            d.line(P + P[:1], fill=COL[c % 12], width=2)
            if len(found) > 1:
                d.text((P[0][0] + 3, P[0][1] + 1), str(c + 1), fill=COL[c % 12], font=fs)
        d.rectangle((0, 0, 70, 24), fill='#000')
        d.text((5, 1), f'{T[i]:.2f}s', fill='#ffe14a', font=f)
        im.paste(p, (q % 4 * (w + 4), q // 4 * (h + 4)))
    y0 = rows * (h + 4) + 4
    W = im.width
    for r, (nm, c, m) in enumerate((('x', 0, k), ('y', 1, k), ('scale', 2, 1), ('turn', 3, 1), ('opacity', 4, 1))):
        Y = y0 + r * (ch // 2 + 6)
        d0.rectangle((0, Y, W, Y + ch // 2), fill='#262629')
        A = [R[:, c] * m for R, _ in found]
        lo, hi = min(np.nanmin(v) for v in A), max(np.nanmax(v) for v in A)
        least = {'x': 8, 'y': 8, 'scale': .05, 'turn': 3, 'opacity': .2}[nm]
        if hi - lo < least:
            lo, hi = (lo + hi - least) / 2, (lo + hi + least) / 2
        for q, v in enumerate(A):
            P = [(64 + (W - 76) * (i - a) / max(1, z - a), Y + 6 + (ch // 2 - 12) * (1 - (v[i] - lo) / (hi - lo))) for i in range(a, z + 1) if not np.isnan(v[i])]
            if len(P) > 1:
                d0.line(P, fill=COL[q % 12], width=2)
        d0.text((4, Y + 2), f'{hi:.4g}', fill='#999', font=fs)
        d0.text((4, Y + ch // 4 - 9), nm, fill='#fff', font=fs)
        d0.text((4, Y + ch // 2 - 18), f'{lo:.4g}', fill='#999', font=fs)
    return im


def follow(src, at, box=None, first=None, last=None, width=960, most=12):
    """Follow `box` (seen at time `at`) from `first` to `last`; no box = everything that stands apart on the ground at that moment.
    Returns (text, image, data); positions are the middle of the thing in pixels of the source."""
    first = max(0., at - 2 if first is None else first)
    last = min(src.dur, at + 2 if last is None else last)
    if last - first > 30:
        raise ValueError(f'{last - first:.0f} s is too long to follow in one go; at most 30')
    T, V = src.all(min(width, src.w), first, last)
    V = V if V.flags['C_CONTIGUOUS'] else np.ascontiguousarray(V)
    k = src.w / V.shape[2]
    i0 = int(np.argmin(np.abs(T - at)))
    if box:
        b = crop_of(box, src.w, src.h)
        B = [tuple(int(round(v / k)) for v in b)]
        if B[0][2] - B[0][0] < 6 or B[0][3] - B[0][1] < 6:
            raise ValueError('that box is too small to follow; take one of at least 12 pixels, or a larger `width`')
    else:
        B = parts(V[i0], most)
        if not B:
            raise ValueError('nothing stands apart on an even ground at that moment: give a box [x0, y0, x1, y1]')
    with ThreadPoolExecutor(8) as ex:
        found = list(ex.map(lambda q: track(V, i0, q, fps=1 / float(np.median(np.diff(T)))), B))
    L, data = [f'{src.what}: followed {len(B)} thing{"s" if len(B) > 1 else ""} seen at {T[i0]:.2f} s, from {T[0]:.2f} to {T[-1]:.2f} s, positions in pixels of {src.w}x{src.h}, y down. Scale, turn and opacity are relative to {T[i0]:.2f} s.'], []
    num = lambda v, c: f'{v:.0f}' if c in 'xy' else f'{v:.1f}' if c == 'turn' else f'{v:.2f}'
    for q, ((R, th), b) in enumerate(zip(found, B)):
        Q = R.copy()
        Q[:, :2] = (Q[:, :2] + .5) * k
        ok = np.flatnonzero(~np.isnan(Q[:, 0]))
        M = moves(T, Q, th.size, k)
        L.append(f"{q + 1}  [{', '.join(str(round(v * k)) for v in b)}] {round((b[2] - b[0]) * k)}x{round((b[3] - b[1]) * k)}: seen {T[ok[0]]:.2f}-{T[ok[-1]]:.2f} s, agreement {np.nanmean(Q[:, 5]):.2f}" + ('' if M else ', does not move'))
        for m in M:
            c = m['what']
            L.append(f"     {c} {num(m['from'], c)} -> {num(m['to'], c)}, {m['start']:.2f} s for {m['seconds']:.2f} s, {'there and back, reaching ' + num(m['back'][0], c) + f" at {m['back'][1]:.2f} s" if m['back'] else m['ease'] + ', within ' + format(m['error'], '.2g') if m['ease'] else 'part of a longer move' if m['cut_short'] else 'no simple easing (see the path)'}" + (', cut short by the range' if m['cut_short'] and m['ease'] else ''))
        data.append({'box': [round(v * k, 1) for v in b], 'moves': M, 'path': [[round(float(T[i]), 4), *(round(float(v), 4) for v in Q[i])] for i in ok]})
    # things that do the same a little later
    st = sorted((min(m['start'] for m in d['moves']), i) for i, d in enumerate(data) if d['moves'])
    if len(st) > 2:
        g = np.diff([s for s, _ in st])
        L.append('Order in which they start: ' + ', '.join(f'{i + 1} at {s:.2f}' for s, i in st) + (f' (steps of {np.median(g) * 1000:.0f} ms)' if np.median(g) > .008 else ''))
    return '\n'.join(L), board(V, T, found, k), {'what': src.what, 'columns': ['t', 'x', 'y', 'scale', 'turn', 'opacity', 'agreement'], 'things': data}
