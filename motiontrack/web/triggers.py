"""What starts each move on a website: the page loading, something scrolling into view, or the scrollbar itself.

One recording cannot tell. At a steady scroll, time and scroll position run side by side, and a move that follows the
one looks just like a move that follows the other. So the same saved page is recorded twice, scrolled at two speeds:

  load    starts at the same moment both times, before anyone scrolls
  view    starts at the same scroll position both times, then takes the same time
  scroll  has the same value at the same scroll position both times (possibly trailing a little behind the scrollbar)
"""
import json
from pathlib import Path

import numpy as np

from .replica import EASES, STEP, _ease, _norm, _one_zero, _numbers, _to3d, bezier

LAGS = (0, .05, .1, .15, .2, .3, .4, .6, .8, 1.2)                      # how far a scroll-driven value may trail, s


class Take:
    """One recording, as numbers over time."""

    def __init__(self, bundle, pseudo=False):
        self.W = json.loads(Path(bundle, 'watch.json').read_text(encoding='utf-8'))
        man = json.loads(Path(bundle, 'manifest.json').read_text(encoding='utf-8'))
        self.dt, self.size = 1 / man['clock']['fps'], (man['viewport']['css_width'], man['viewport']['css_height'])
        self.names, fr = self.W['names'], self.W['frames']
        self.F, self.y = len(fr), np.array([f['scroll'][1] for f in fr], float)
        self.t = np.arange(self.F) * self.dt
        moved = np.flatnonzero(np.diff(self.y) != 0)
        self.scrolls = self.t[moved[0]] if len(moved) else np.inf
        raw = {}
        for i, f in enumerate(fr):
            for id, p, v, before in f['ch']:
                raw.setdefault((id, p), [(0, before)]).append((i, v))
        self.ch = {}
        for (id, p), pts in raw.items():
            real = p.split('|')[-1]                                    # '::after|transform': a line under a link, mostly
            if real in STEP or real[0] in '#-' or real == 'will-change' or (p[0] == ':' and not pseudo):
                continue
            split = [_numbers(v) for v in _one_zero([_norm(real, v) for _, v in pts])]
            if real == 'transform':
                split = [_to3d(*s) for s in split]
            if len({s[0] for s in split}) > 1 or not split[0][1]:
                split = _padded(real, [v for _, v in pts])
                if split is None:
                    continue
            V, k = [], 0
            for i in range(self.F):
                while k + 1 < len(pts) and pts[k + 1][0] <= i:
                    k += 1
                V.append(split[k][1])
            self.ch[id, p] = split[0][0], np.array(V)

    def box(self, id, i):
        """Where an element is at frame i, or at the nearest frame that shows it."""
        fr = self.W['frames']
        for d in range(self.F):
            for j in (i + d, i - d):
                if 0 <= j < self.F and str(id) in fr[j]['box']:
                    return fr[j]['box'][str(id)], j
        return None, None


def _padded(p, vals):
    """inset(5%) and inset(5% 10% round 18px) are the same shape written shorter: spell both out, each side in its own unit."""
    rows = []
    for v in vals:
        if v == 'none':
            v = 'inset(0px)'
        if not v.startswith('inset('):
            return None
        a, _, r = v[6:-1].partition(' round ')
        a = a.split()
        a = (a * 4)[:4] if len(a) == 1 else a + a[:2] if len(a) == 2 else a + [a[1]] if len(a) == 3 else a
        rows.append(a + (r.split() or ['0px'])[:1])
    zero = lambda x: not any(c in x for c in '123456789')
    unit = lambda x: '%' if x.endswith('%') else 'px'
    units = [next((unit(r[k]) for r in rows if not zero(r[k])), None) for k in range(5)]
    side = next((u for u in units[:4] if u), '%')                      # a side that never moves goes with the others
    units = [u or side for u in units[:4]] + [units[4] or 'px']
    out = [_numbers('inset(' + ' '.join('0' + u if zero(x) else x for x, u in zip(r[:4], units)) + ' round ' + ('0' + units[4] if zero(r[4]) else r[4]) + ')') for r in rows]
    return out if len({o[0] for o in out}) == 1 else None


def spans(V, join=2):
    """Stretches of frames [a, b] in which a value changes. Pauses up to `join` frames belong to the same move."""
    r = np.ptp(V, axis=0).max() or 1
    on = np.flatnonzero((np.abs(np.diff(V, axis=0)) > 1e-4 * r).any(1))
    out = []
    for k in on:
        if out and k - out[-1][1] <= join:
            out[-1][1] = k + 1
        else:
            out.append([k, k + 1])
    return out


def progress(V, a, b):
    """0..1 along the straight line from V[a] to V[b], and how far the values leave that line (share of the move)."""
    d = V[b] - V[a]
    w = np.where(np.ptp(V[a:b + 1], axis=0) > 1e-9, 1 / np.maximum(np.ptp(V[a:b + 1], axis=0), 1e-9), 0)
    n = float(((d * w) ** 2).sum())
    if n < 1e-9:
        return None, 1.0
    q = ((V[a:b + 1] - V[a]) * w) @ (d * w) / n
    return q, float(np.abs((V[a:b + 1] - V[a] - q[:, None] * d) * w).max())


def trail(y, dt, lag):
    """The scroll position as an element sees it that follows the scrollbar with a delay."""
    if not lag:
        return y
    k, out = 1 - np.exp(-dt / lag), y.copy()
    for i in range(1, len(y)):
        out[i] = out[i - 1] + (y[i] - out[i - 1]) * k
    return out


def _by_scroll(A, B, Va, Vb, on):
    """(lag, error): the delay for which both recordings give one curve of value over scroll position. The error is
    measured only where the value is changing (frames `on` of the first recording): standing still fits anything."""
    r, best = np.maximum(np.ptp(np.vstack([Va, Vb]), axis=0), 1e-9), (0, 9.0)
    for lag in LAGS:
        ya, yb = trail(A.y, A.dt, lag), trail(B.y, B.dt, lag)
        k = on & (ya <= yb.max())
        if k.sum() < 3:
            continue
        up = np.maximum.accumulate(yb) + np.arange(len(yb)) * 1e-7
        e = max(np.percentile(np.abs(np.interp(ya[k], up, Vb[:, c]) - Va[k, c]) / r[c], 90) for c in range(Va.shape[1]) if r[c] > 1e-6)
        if e < best[1] - .004:
            best = lag, float(e)
    return best


def unturned(V):
    """A 2D matrix as x, y, angle, width, height, lean. Something that turns does not go straight from matrix to matrix."""
    a, b, c, d, x, y = (V[:, [0, 1, 4, 5, 12, 13]] if V.shape[1] == 16 else V).T
    w = np.hypot(a, b)
    h = np.where(w > 1e-9, (a * d - b * c) / np.maximum(w, 1e-9), np.hypot(c, d))
    return np.round(np.c_[x, y, np.degrees(np.unwrap(np.arctan2(b, a))), w, h, (a * c + b * d) / np.maximum(w, 1e-9)], 4)     # rounded: noise is not a move


def _begun(T, V, a, b):
    """When a move started, and when it had covered half and nine tenths of its way: sharper than its last frame."""
    q, _ = progress(V, a, b)
    if q is None:
        return T.t[a], 0.0, 0.0
    at = lambda v: T.t[a] + T.dt * float(np.interp(v, np.maximum.accumulate(q) + np.arange(len(q)) * 1e-9, np.arange(len(q))))
    return T.t[a], at(.5) - T.t[a], at(.9) - T.t[a]


def _cause(A, B, ta, tb):
    """(scroll position, delay) that explains a move starting at ta in one recording and at tb in the other: something
    passed that position, and the move followed after that delay. None if no position does."""
    y = np.arange(0, min(A.y.max(), B.y.max()), 4.0)
    when = lambda T: np.interp(y, np.maximum.accumulate(T.y) + np.arange(T.F) * 1e-7, T.t)
    a, b = when(A), when(B)
    off, late = np.abs((b - a) - (tb - ta)), ta - a
    ok = (late > -1.5 * A.dt) & (late < 4)
    if not ok.any():
        return None
    k = int(np.argmin(np.where(ok, off, 9)))
    return (float(y[k]), max(0.0, float(late[k]))) if off[k] <= 1.5 * A.dt else None


def together(T, M):
    """Parts that make the same move share one curve and duration. Caught at other moments between two frames, the same curve
    can pass for its neighbour, so all of them decide: the one that fits the whole family best."""
    fam = {}
    for m in M:
        if m.get('curve') and m['trigger'] != 'scroll':
            size = np.abs(np.asarray(m['b']) - m['a']).max() or 1
            for f in fam.setdefault((*T.names[m['id']][:2], m['p'], m['form'], m['trigger']), []):
                if np.abs(np.asarray(f[0]['a']) - m['a']).max() < .02 * size and np.abs(np.asarray(f[0]['b']) - m['b']).max() < .02 * size and abs(f[0]['dur'] - m['dur']) < .4 * max(f[0]['dur'], m['dur']):
                    f.append(m)
                    break
            else:
                fam[(*T.names[m['id']][:2], m['p'], m['form'], m['trigger'])].append([m])
    for f in (f for g in fam.values() for f in g):
        ways = {(str(m['curve']), round(m['dur'], 2)): (m['curve'], m['dur']) for m in f}
        if len(ways) < 2:
            continue
        runs = [(m, min((progress(v, m['i'], m['j']) for v in ([T.ch[m['id'], m['p']][1]] + ([unturned(T.ch[m['id'], m['p']][1])] if m['p'] == 'transform' and T.ch[m['id'], m['p']][1].shape[1] in (6, 16) else []))), key=lambda r: r[1])[0], T.t[m['i']:m['j'] + 1]) for m in f]
        best = None
        for c, d in ways.values():
            e = EASES[c] if isinstance(c, str) else lambda p, c=c: bezier(c, p)
            off, at = [], []
            for m, q, t in runs:
                s = m['start'] + np.linspace(-.6, .6, 37) * T.dt
                r = [np.sqrt(np.mean((np.asarray(e(np.clip((t - v) / d, 0, 1))) - q) ** 2)) for v in s]
                off.append(min(r))
                at.append(float(s[int(np.argmin(r))]))
            if best is None or max(off) < best[0]:
                best = max(off), c, d, at
        if best[0] > .012:                                             # no one curve is right for all: they are not one family
            continue
        for m, s in zip(f, best[3]):
            m.update(curve=best[1], dur=best[2], start=s)
    return M


def find(A, B):
    """Every move both recordings show: dicts with id, p, form, trigger, start, dur, curve, a, b (values), y, delay."""
    out = []
    for (id, p), (form, Va) in A.ch.items():
        if (id, p) not in B.ch or B.ch[id, p][0] != form or A.names[id][:2] != B.names[id][:2]:
            continue
        Vb = B.ch[id, p][1]
        sa, sb = spans(Va), spans(Vb)
        if np.ptp(Va, axis=0).max() < 1e-6:
            continue
        lag, e = 0, 9.0
        late = [s for s in sa if A.t[s[0]] >= A.scrolls - A.dt]
        if late and sb and A.y[late[-1][1]] - A.y[late[0][0]] > 40:
            on = np.zeros(A.F, bool)
            for a, b in late:
                on[a:b + 1] = True
            lag, e = _by_scroll(A, B, Va, Vb, on)
        if e <= .02 and lag == 0:
            # tied to the scrollbar itself. Without smooth scrolling it moves in one-frame jumps, one per wheel notch
            a, b = late[0][0], late[-1][1]
            out.append(dict(id=id, p=p, form=form, trigger='scroll', i=a, j=b, start=A.t[a], dur=A.t[b] - A.t[a], a=Va[a], b=Va[b], bend=0.0, cut=b >= A.F - 2,
                            y=(A.y[a], A.y[b]), delay=0, lag=0, err=e))
            sa = [s for s in sa if s not in late]
        for a, b in sa:
            if b - a < 2:
                continue
            q, bend = progress(Va, a, b)
            if bend >= .03 and p == 'transform' and Va.shape[1] in (6, 16):
                q, bend = min((q, bend), progress(unturned(Va), a, b), key=lambda r: r[1])
            ta, ha, na = _begun(A, Va, a, b)
            got = None
            for c, d in sb:                                            # the same move in the other recording: same path, same pace
                if np.abs(Vb[c] - Va[a]).max() + np.abs(Vb[d] - Va[b]).max() * (b < A.F - 2) > .05 * np.ptp(Va, axis=0).max():
                    continue
                tb, hb, nb = _begun(B, Vb, c, d)
                if b < A.F - 2 and (abs(ha - hb) > 2 * A.dt or abs(na - nb) > 2.5 * A.dt):
                    continue
                if abs(ta - tb) <= 1.2 * A.dt:
                    got = 'load', None, ta
                    break
                why = _cause(A, B, ta, tb)
                if why and got is None:
                    got = 'view', *why
            if got is None and e <= .08:
                got = 'scroll', None, 0
            mv = dict(id=id, p=p, form=form, trigger=got[0] if got else '?', i=a, j=b, start=ta, dur=A.t[b] - ta, a=Va[a], b=Va[b], bend=bend,
                      cut=b >= A.F - 2 or a == 0, y=got and got[1], delay=got and got[2], lag=lag, err=e)
            if mv['trigger'] == 'scroll':                              # the whole scroll-driven part is one move
                k = late[-1][1]
                out.append(dict(mv, j=k, b=Va[k], y=(A.y[a], A.y[k])))
                break
            if q is not None and bend < .03 and b - a >= 3:
                f = _ease(A.t[a:b + 1] * 1000, q, .012, b < A.F - 1)
                if f:
                    mv.update(start=f[0] / 1000, dur=(f[1] - f[0]) / 1000, curve=f[2], b=Va[a] + (Va[b] - Va[a]) * f[3])
            out.append(mv)
    return together(A, out)
