"""Sections that stay pinned, grow or shrink while you scroll, and page colours that belong to a section.

Sites build these in many ways (sticky boxes, scripts, CSS variables), so nothing here looks at how. Only where each
element is on the screen for each scroll position counts, and both recordings (two scroll speeds) must agree on it."""
import numpy as np

from .replica import _lines, _numbers
from .triggers import spans


def _path(T, id, late=0):
    """(scroll, visible boxes) of one element over the frames that show it, one row per scroll position. `late`: the page
    answers that many frames after the scroll."""
    k = [i for i, f in enumerate(T.W['frames']) if str(id) in f['box'] and T.t[i] >= T.scrolls - 2 * T.dt]
    if len(k) < 6:
        return None
    X = np.array([T.W['frames'][i]['box'][str(id)] for i in k], float)
    clip = T.ch.get((id, 'clip-path'))
    if clip and clip[0].startswith('inset('):                          # growing by a clip looks the same as growing in size
        sides = clip[0][6:-1].split(' round ')[0].split()
        which = {1: (0, 0, 0, 0), 2: (0, 1, 0, 1), 3: (0, 1, 2, 1), 4: (0, 1, 2, 3)}[len(sides)]        # CSS shorthand
        c = clip[1][k]
        in_ = [c[:, n] / 100 * X[:, 3 if e in (0, 2) else 2] if '%' in sides[n] else c[:, n] for e, n in enumerate(which)]
        X = np.c_[X[:, 0] + in_[3], X[:, 1] + in_[0], X[:, 2] - in_[1] - in_[3], X[:, 3] - in_[0] - in_[2]]
    y, u = np.unique(T.y[k], return_index=True)
    if late:                                                           # sizes belong to the scroll position of an earlier frame
        X = X.copy()
        seen = T.y[np.maximum(np.array(k) - late, 0)]
        order = np.argsort(seen, kind='stable')
        for c in (0, 2):
            X[:, c] = np.interp(T.y[k], seen[order], X[order, c])
    return y, X[u]


def _corner(T, id):
    """Corner radius in px over scroll, or None."""
    y, r, last, any_ = [], [], None, False
    for i, f in enumerate(T.W['frames']):
        for e, p, v, before in f['ch']:
            if e == id and p == 'border-top-left-radius':
                if last is None:
                    y += [0.0]
                    r += [before]
                last, any_ = v, True
                y.append(T.y[i])
                r.append(v)
    clip = T.ch.get((id, 'clip-path'))
    if not any_ and clip and clip[0].startswith('inset(') and ' round ' in clip[0]:
        r = clip[1][:, len(clip[0][6:].split(' round ')[0].split())]
        if np.ptp(r) > 1:
            return T.y, r
    if not any_:
        return None
    box = T.box(id, 0)[0]
    px = lambda v: _numbers(v)[1][0] * (box[2] / 100 if v.split()[0].endswith('%') and box else 1)
    return np.array(y, float), np.array([px(v) for v in r], float)


def find_stages(A, B):
    """[{id, height, pin: screens it stays, top, grow: {in, out, inset, corner}}], outermost elements only."""
    vw, vh = A.size
    got = {}
    for id in range(len(A.names)):
        a, b = _path(A, id), _path(B, id)
        if a is None or b is None or np.ptp(a[0]) < .3 * vh:
            continue
        (y, X), (yb, Xb) = a, b
        if X[:, 2].max() < .3 * vw or X[:, 3].max() < .3 * vh:
            continue
        inside = (y >= yb[0]) & (y <= yb[-1])                          # both speeds must show the same place and size
        if inside.sum() < 6 or max(np.percentile(np.abs(np.interp(y[inside], yb, Xb[:, c]) - X[inside, c]), 90) for c in range(4)) > 3:
            continue
        # the page may set its sizes a frame or two after the scroll: the right delay makes both speeds agree best
        off = [float(np.abs(np.interp(y[inside], *(lambda q: (q[0], q[1][:, 2]))(_path(B, id, n))) - _path(A, id, n)[1][inside, 2]).mean()) for n in range(4)]
        late = int(np.argmin(np.round(off, 2)))
        (y, X), (yb, Xb) = _path(A, id, late), _path(B, id, late)
        st = dict(id=id, late=late, height=round(float(np.median(X[:, 3])) / vh, 3))
        flat = np.abs(np.diff(X[:, 1])) < .05 * np.diff(y)
        runs = [s for s in spans(np.cumsum(np.r_[0, flat])[:, None].astype(float), join=1) if y[s[1]] - y[s[0]] > .2 * vh]
        moves = np.ptp(X[:, 1]) > .2 * vh
        if runs and moves:
            s = max(runs, key=lambda s: y[s[1]] - y[s[0]])
            top = float(np.median(X[s[0]:s[1] + 1, 1]))
            # where it is stuck, continued from how it came in and how it leaves: sharper than the frames themselves
            before, after = (y < y[s[0]]) & (X[:, 1] > top + 2), (y > y[s[1]]) & (X[:, 1] < top - 2)
            y0 = float(np.median(X[before, 1] + y[before])) - top if before.any() else y[s[0]]
            y1 = float(np.median(X[after, 1] + y[after])) - top if after.any() else None
            st.update(pin=round((y1 - y0) / vh, 3) if y1 is not None else None, top=round(top / vh, 3), y0=y0, y1=y1)
        else:
            y0 = float(np.median(X[:, 1] + y))
            st.update(pin=0, top=0, y0=y0, y1=y0)
        side = np.c_[X[:, 0], vw - X[:, 0] - X[:, 2]]
        if np.ptp(side, axis=0).max() > .01 * vw or np.ptp(X[:, 3]) > .03 * vh:
            k = _lines(y, np.c_[side, X[:, 3]], np.array([1.5, 1.5, 1.5]))
            w = X[:, 2]
            full = np.flatnonzero(w >= w.max() - 1.5)
            i, o = [q for q in k if y[q] <= y[full[0]]], [q for q in k if y[q] >= y[full[-1]]]
            g = dict(inset=[round(float(side[0].mean()), 1), round(float(side[full[0]].mean()), 1)])

            def ramp(m):
                """Scroll positions where a straight change of the width begins and ends."""
                q = m & (w > w.min() + 2) & (w < w.max() - 2)
                if q.sum() < 2:
                    return None
                c = np.polyfit(w[q], y[q], 1)
                return float(np.polyval(c, w.min())), float(np.polyval(c, w.max()))
            up, down = ramp(y <= y[full[0]]), ramp(y >= y[full[-1]])
            place = y0 + top if st['pin'] else y0
            if up:
                g['in'] = [round((place - v) / vh, 2) for v in up]                       # where its top is, in screens from above
            if down and st['y1'] is not None:
                low = place + st['height'] * vh + (st['pin'] or 0) * vh
                g['out'] = [round((low - v) / vh, 2) for v in down[::-1]]                # where its lower edge is
            r = _corner(A, id)
            if r is not None and np.ptp(r[1]) > 1:
                g['corner'] = [round(float(r[1].max()), 1), round(float(r[1].min()), 1)]
            if up or down:
                st['grow'] = g
        if st['pin'] or 'grow' in st:
            got[id] = st
    up = lambda id: A.names[id][3]
    out = []
    for id, s in got.items():                                          # children only go along; but one that grows inside a pinned box is the real one
        p, kin = up(id), None
        while p >= 0:
            if p in got:
                kin = p
                break
            p = up(p)
        if kin is None or ('grow' in s and 'grow' not in got[kin]):
            out.append(dict(s, inside=kin))
    drop = {s['inside'] for s in out if s['inside'] is not None}
    return [s for s in out if s['id'] not in drop]


def find_zones(A, B, stages=()):
    """Page colours that switch at a scroll position: [{id, y, colour, dur, on: {...}, off: {...}}]. Each switch is named by the
    section whose top passes the height `at` (in screens) at that moment; both switches of one page share that height."""
    vh, out = A.size[1], []
    for (id, p), (form, V) in A.ch.items():
        if p != 'background-color' or (id, p) not in B.ch:
            continue
        box = A.box(id, 0)[0]
        if not box or box[2] < .95 * A.size[0] or box[3] < vh:
            continue
        a, b = spans(V), spans(B.ch[id, p][1])
        if len(a) != 2 or len(b) != 2 or np.abs(V[a[0][0]] - V[a[1][1]]).max() > 6:
            continue
        # where, and how many frames late: one delay must bring both speeds to the same place at both switches
        at = lambda T, s, n: float(T.y[max(s[0] - n, 0)])
        n = min(range(8), key=lambda n: sum(abs(at(A, p, n) - at(B, q, n)) for p, q in zip(a, b)) + 2 * n)
        ys = [(at(A, p, n) + at(B, q, n)) / 2 for p, q in zip(a, b)]
        if max(abs(at(A, p, n) - at(B, q, n)) for p, q in zip(a, b)) > .06 * vh:
            continue
        tops = {}
        for e in range(len(A.names)):
            w = _path(A, e)
            if w is None or w[1][:, 2].max() < .6 * A.size[0] or w[1][:, 3].max() < .3 * vh:
                continue
            q = (w[1][:, 1] < vh - 2) & (w[1][:, 1] > 2)
            if q.any():
                tops[e] = float(np.median(w[1][q, 1] + w[0][q]))
        best = None
        for e0, t0 in tops.items():
            for e1, t1 in tops.items():
                f0, f1 = (t0 - ys[0]) / vh, (t1 - ys[1]) / vh
                if t1 > t0 and -.05 < f0 < 1.05 and abs(f0 - f1) < .06 and (best is None or abs(f0 - f1) + .1 * abs(f0 - .5) < best[0]):
                    best = abs(f0 - f1) + .1 * abs(f0 - .5), e0, e1, (f0 + f1) / 2
        z = dict(id=id, y=ys, late=n, colour=[V[a[0][0]].tolist(), V[a[0][1]].tolist()], dur=round(float(np.median([A.t[q[1]] - A.t[q[0]] for q in a])), 2))
        if best:
            z.update(on=best[1], off=best[2], at=round(best[3], 2))
        for s in stages:                                               # inside a held section: how long after it stuck
            if s['pin'] and s['y0'] <= ys[0] <= s['y1']:
                z['held'] = round((ys[0] - s['y0']) / vh, 2)
        out.append(z)
    return out
