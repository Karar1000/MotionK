"""Motion inside a 2D canvas, from the drawing commands `glwatch.js` wrote down. Like `glmotion.py`, but every number of
every command may move (a circle's place and size, a rotation, an opacity inside a colour), pictures are drawn on top of
each other, and other canvases that are never shown can take part."""
import json
import re

import numpy as np
from scipy.optimize import least_squares

HIT = re.compile(r'(draw(Arrays|Elements|Range|Image)|clear$|clearRect$|fill(Rect|Text)?$|stroke(Rect|Text)?$|putImageData$)')
FINE = 2e-5
EASED, CURVES = 40, 300            # so many values may fail to match a known easing / become curves; the rest is kept per frame
WORTH = .3                         # a curve with more pieces than this share of its frames says no more than the values themselves
LABELS = dict(arc='x,y,radius,from,to', ellipse='x,y,width,height,turn,from,to', rect='x,y,width,height', roundRect='x,y,width,height,corner',
              fillRect='x,y,width,height', strokeRect='x,y,width,height', clearRect='x,y,width,height', moveTo='x,y', lineTo='x,y',
              translate='x,y', scale='x,y', rotate='turn', fillText='text,x,y,max', strokeText='text,x,y,max',
              quadraticCurveTo='bend x,bend y,x,y', bezierCurveTo='out x,out y,in x,in y,x,y')
NAMES = dict(arc='circle', rect='box', roundRect='box', fillRect='box', strokeRect='box outline', clearRect='wiped area', fillText='text', strokeText='text outline', drawImage='picture',
             lineTo='line point', moveTo='line start', quadraticCurveTo='curve point', bezierCurveTo='curve point')
EXACT = {'size', 'canvas', 'putImageData', 'whole'}
number = lambda a: type(a) in (int, float)


def _kind(a):
    if type(a) in (int, float):
        return '#'
    if type(a) is str:
        return 's'
    if type(a) is dict:
        if 'v' in a:
            return 'v', len(a['v'])
        for k in ('p', 'd', 'u', 'm', 'bm'):
            if k in a:
                return k
        return json.dumps(a)
    return a


def _shape(op):
    return op[0], op[1], op[2], tuple(map(_kind, op[3] or ()))


def _refs(op):
    yield op[2]
    for a in op[3] or ():
        if type(a) is dict:
            yield a.get('o')
            yield a.get('s')


def _renumber(frames):
    """Gradients, paths and helper canvases made for one frame only get the same numbers in every frame."""
    born, last = {}, {}
    for f, ops in enumerate(frames):
        for op in ops:
            if op[1] is not None:
                born.setdefault(op[1], f)
            for r in _refs(op):
                if r:
                    last[r] = f
    for f, ops in enumerate(frames[1:], 1):
        new = {}
        for op in ops:
            i = op[1]
            if i is not None and born[i] == f and last.get(i, f) == f and i not in new:
                new[i] = 10 ** 9 + len(new)
        if new:
            for op in ops:
                op[1], op[2] = new.get(op[1], op[1]), new.get(op[2], op[2])
                op[3] = [dict(a, **{k: new[a[k]] for k in 'os' if a.get(k) in new}) if type(a) is dict else a for a in op[3] or []]
    return frames


def _colour(v):
    m = re.fullmatch(r'#([0-9a-fA-F]{6}|[0-9a-fA-F]{3})', v)
    if m:
        h = m[1] if len(m[1]) == 6 else ''.join(c * 2 for c in m[1])
        return f'rgba({int(h[:2], 16)}, {int(h[2:4], 16)}, {int(h[4:], 16)}, 1)'
    m = re.fullmatch(r'rgb\(([^,()]*),([^,()]*),([^,()]*)\)', v)
    return f'rgba({m[1].strip()}, {m[2].strip()}, {m[3].strip()}, 1)' if m else re.sub(r'\s*,\s*', ', ', v)


def _clean(frames):
    """Per frame: does it draw on the canvas, does it start by wiping it, and does it wipe every canvas it draws on?"""
    draws, wiped, whole = [], [], []
    for ops in frames:
        seen, first = set(), {}
        for op in ops:
            if op[0] == 'canvas':
                seen.add(op[1])
            elif op[0] in ('whole', 'size', 'reset'):
                seen.add(op[2])
            elif HIT.match(op[0]):
                first.setdefault(op[2], op[2] in seen)
        draws.append(0 in first)
        wiped.append(first.get(0, False))
        whole.append(all(first.values()))
    return draws, wiped, whole


_shapes = {}


def _known(t, V, tol):
    """The moves of these numbers as known easings, or None: ([start, end, from, to, easing] each, whole milliseconds?).
    Unlike `replica._ease` a move may have begun before the first frame, and the page may have read its time from
    Date.now(), which only counts whole milliseconds: at the start of a quick move that is easy to see."""
    from .replica import EASES
    still = (np.abs(np.diff(V, axis=0)) <= tol * .02).all(1)
    spans, k, F = [], 0, len(V)
    while k < F - 1:
        if still[k]:
            k += 1
            continue
        j = k
        while j < F - 1 and not (still[j] and still[min(j + 1, F - 2)]):
            j += 1
        spans.append((k, j))
        k = j
    if not 0 < len(spans) <= 6 or min(j - k for k, j in spans) < 5:
        return None
    for floor in (False, True):
        clock, out = np.floor(t) if floor else t, []
        for k, j in spans:
            x, W = clock[max(0, k - 2):j + 1], V[max(0, k - 2):j + 1]   # with the rest before it: many curves look alike from any later start
            y = W[:, int(np.argmax(np.abs(W[-1] - W[0]) / tol))]
            if np.ptp(y) < 1e-9:
                return None
            y = (y - y[0]) / np.ptp(y)

            def off(v, f):                               # the place and size of the move follow from its times
                p = f(np.clip((x - v[0]) / max(v[1] - v[0], 1), 0, 1))
                q = p - p.mean()
                return p, (y - y.mean()) - q * (q @ y) / max(q @ q, 1e-12)
            dt, T, key = t[1] - t[0], t[j] - t[k], (floor, round(float(t[k]), 3), tuple(np.round(y, 4)))
            if key not in _shapes:
                tries = [(np.abs(off(v, f)[1]).max(), v, n) for n, f in EASES.items() for v in ((t[k] - a * dt, t[k] + T * m) for a in (0, .9) for m in (.97, 1.2, 1.6))]
                best = (9, None, None)
                for _, v, n in sorted(tries, key=lambda b: b[0])[:4]:
                    r = least_squares(lambda v: off(v, EASES[n])[1], v, x_scale=dt, max_nfev=30, bounds=([t[k] - 20 * dt, t[k] + T * .5], [t[k] + 2 * dt, t[k] + 4 * T]))
                    best = min(best, (np.abs(r.fun).max(), tuple(r.x), n), key=lambda b: b[0])
                    if best[0] < 1e-6:
                        break
                _shapes[key] = best
            _, v, n = _shapes[key]
            for a, b in [(0, round(v[1]))] * (k == 0) + [(round(v[0]), round(v[1])), v]:       # from the page's start, or whole milliseconds, where that fits as well
                p = off((a, b), EASES[n])[0]
                M = np.stack([1 - p, p], 1)
                ends = np.linalg.lstsq(M, W, rcond=None)[0]
                if (np.abs(M @ ends - W) <= np.maximum(tol, 2e-8 * np.abs(W).max())).all():
                    out.append([round(float(a), 3), round(float(b), 3), ends[0].round(9).tolist(), ends[1].round(9).tolist(), n])
                    break
            else:
                break
        if len(out) == len(spans):
            return out, floor
    return None


def _cuts(rows):
    """After which frames a command jumps instead of moving: the 5th line of a web of lines may be another line in the next
    frame, and must not fly there. A real move takes about the same step in the frame before or after."""
    V = np.array([[v for v in r if number(v)] for r in rows], float)
    if len(V) < 3 or not V.size:
        return list(range(len(V) - 1))
    d = np.diff(V, axis=0)
    size, turn = np.abs(d).max(1), np.abs(np.diff(d, axis=0)).max(1)
    near = np.minimum(np.r_[np.inf, turn], np.r_[turn, np.inf])
    return [int(j) for j in np.nonzero((size > 0) & ~(near <= .6 * size))[0]]


def fit_canvas(c, total, dt, eased=EASED):
    """One canvas as the player reads it. In a command's arguments {c: n, i: j} is number j of curve n, {c: n} the text
    curve n gives, and {k: [...]} one value per frame (l: numbers in between are fine, but not after the frames listed
    as a command's fifth part)."""
    from .glmotion import _segments
    from .replica import _norm, _numbers, fit_channel
    late = total - len(c['frames'])
    frames = _renumber([[] for _ in range(late)] + c['frames'])
    settled = [''] * late + c['rest']
    draws, wiped, whole = _clean(frames)
    since = [0]                                                 # to draw frame k again, draw from here on
    for k in range(1, total):
        since.append(k if draws[k] and wiped[k] else since[-1])
    rest = frames[1:]
    spans = _segments(rest, _shape)
    within = {i: (a, n) for a, n in spans for i in range(a, a + n)}

    series, order = {}, []                                      # the n-th time a frame gives a command it is taken to be the same thing
    place = []
    for i, ops in enumerate(rest):
        count, here = {}, []
        for op in ops:
            k = (op[2], op[0], len(op[3] or ()))
            count[k] = count.get(k, 0) + 1
            k = (*k, count[k])
            if k not in series:
                series[k] = {}
                order.append(k)
            series[k][i] = op[3] or []
            here.append(k)
        place.append(here)

    ch, curve, made, named, tried = [], {}, {}, {}, [0]

    def add(what, text, n):
        same = (what, tuple(text))
        if same not in made:
            f = fit_channel('gl|--' + what, text, dt, FINE, True)
            if len(f['s']) == 1 and f['s'][0][1] - f['s'][0][0] > 3.5 * dt:
                f['s'][0][4], f['kind'] = 'none', 'eased'       # one straight piece: constant speed
            elif len(f['s']) > 3 and tried[0] < eased:            # not simply straight: try the known easings
                V = np.array([_numbers(_norm('--', v))[1] for v in text])
                got = _known((np.arange(len(V)) + 1) * dt, V, np.maximum(np.ptp(V, axis=0) * FINE, 1e-9))
                if got:                                          # the player reads `ms` with a clock of whole milliseconds
                    f = dict(f, kind='eased', s=[[a - dt, b - dt, *m] for a, b, *m in got[0]], **(dict(ms=1) if got[1] else {}))
                else:
                    tried[0] += 1
                    f = fit_channel('gl|--' + what, text, dt, FINE)
            if len(f['s']) > max(3, WORTH * n):
                made[same] = None
            else:
                named[what] = named.get(what, 0) + 1
                f['p'] += f' {named[what]}' if named[what] > 1 else ''
                for s in f['s']:
                    s[0], s[1] = s[0] + dt, s[1] + dt           # the first frame belongs to the setup
                made[same] = len(ch)
                ch.append(dict(f, id=c['id']))
        return made[same]

    for k in order:
        name, at = k[1], series[k]
        if name in EXACT or len(ch) >= CURVES or len(at) < 3 or all(within[i][1] == 1 for i in at):
            continue
        what, now, rows = NAMES.get(name, name.lstrip('=')), at[min(at)], []
        for i in range(len(rest)):
            now = at.get(i, now)
            rows.append(now)
        cols = [j for j in range(k[2]) if all(number(r[j]) and r[j] == r[j] for r in rows) and any(r[j] != rows[0][j] for r in rows)]
        if cols:
            label = LABELS.get(name, '').split(',') if name in LABELS else []
            tag = [label[j] if j < len(label) else '' if k[2] == 1 else 'value ' + 'abcdefghijklmnop'[j % 16] for j in cols]
            n = add(what, [', '.join(f'{t} {r[j]:.9g}'.strip().replace('e+', 'e') for t, j in zip(tag, cols)) for r in rows], len(at))
            for m, j in enumerate(cols if n is not None else []):
                curve[k, j] = dict(c=n, i=m)
        for j in range(k[2]):
            if name[0] == '=' and all(type(r[j]) is str for r in rows) and any(r[j] != rows[0][j] for r in rows):
                text = [_norm('--', _colour(r[j])) for r in rows]
                if len({_numbers(v)[0] for v in text}) == 1:
                    n = add(what, text, len(at))
                    if n is not None:
                        curve[k, j] = dict(c=n)

    segs = []
    for a, n in spans:
        ops = []
        for j, op in enumerate(rest[a]):
            if op[0] == 'whole':
                continue
            rows, args = [f[j][3] or [] for f in rest[a:a + n]], []
            for i, x in enumerate(op[3] or []):
                if n == 1 or all(r[i] == x for r in rows):
                    args.append(x)
                elif (place[a][j], i) in curve:
                    args.append(curve[place[a][j], i])
                else:
                    args.append(dict(k=[r[i] for r in rows], **(dict(l=1) if number(x) and op[0] not in EXACT else {})))
            moving = n > 1 and any(type(x) is dict and ('c' in x or 'l' in x) for x in args)
            cut = _cuts([[v for v, x in zip(r, args) if type(x) is dict] for r in rows]) if moving else []
            ops.append([op[0], op[1], op[2], args] + ([cut] if cut else []))
        f = range(a + 1, a + 1 + n)
        segs.append(dict(at=a + 1, n=n, ops=ops, keeps=int(any(not whole[k] or settled[k] != settled[a] for k in f))))
    fonts = list(dict.fromkeys(op[3][0] for f in frames for op in f if op[0] == '=font' and type(op[3][0]) is str))[:30]
    return dict(id=c['id'], kind='2d', attrs=c['attrs'], size=c['size'], self=c['self'], setup=[op for op in frames[0] if op[0] != 'whole'], segs=segs, ch=ch,
                drawn=[int(v) for v in draws], since=since, fonts=fonts, points=0)
