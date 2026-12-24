"""Recreate a website's motion and check it honestly.

The page is recorded on a frozen clock while `watch.js` reads how every element changes. The result is a still copy
of the page with every script removed, moved only by the curves fitted here. That copy is then recorded the same way
and compared with the original frame by frame. (Injecting code into the live page cannot be trusted as a check:
the site's own scripts keep running underneath and make any result look right.)

  python -m motiontrack.web.replica https://example.com out_dir --seconds 5 --scroll 1500"""
import argparse
import json
import math
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import least_squares

from . import glmotion
from .recorder import record_page, replay_bundle

HERE = os.path.dirname(os.path.abspath(__file__))
NUM = re.compile(r'(?<![\w#.])-?\d+(?:\.\d+)?(?:e-?\d+)?')
STEP = ('#here', '#text', '#shadow', '#value', 'display', 'visibility', 'pointer-events', 'position')
NONE = {'transform': 'matrix(1, 0, 0, 1, 0, 0)', 'translate': '0px 0px', 'scale': '1 1', 'rotate': '0deg'}


def _norm(p, v):
    """One spelling per meaning, so that a value's numbers can be followed over time."""
    if v == 'none' and p in NONE:
        return NONE[p]
    if p in ('translate', 'scale') and len(v.split()) == 1:
        return f'{v} {"0px" if p == "translate" else v}'
    m = re.fullmatch(r'rgb\(([^)]*)\)', v)
    return f'rgba({m[1]}, 1)' if m else v


def _numbers(v):
    return NUM.sub('\0', v), [float(x) for x in NUM.findall(v)]


def _one_zero(vals):
    """Nothing is nothing in any unit: a 0px among percentages is written as 0%, so that the move is not cut in two."""
    split = [_numbers(v) for v in vals]
    real = {f for f, n in split if any(n)}
    if len({f for f, _ in split}) < 2 or len(real) != 1:
        return vals
    want, bare = real.pop(), lambda f: re.sub('\0(px|%)', '\0', f)
    return [want.replace('\0', '0') if f != want and not any(n) and bare(f) == bare(want) else v for v, (f, n) in zip(vals, split)]


def _to3d(form, nums):
    """matrix(...) -> matrix3d(...), for elements that switch between the two while they move."""
    if form.startswith('matrix(') and len(nums) == 6:
        a, b, c, d, e, f = nums
        return 'matrix3d(' + ', '.join(['\0'] * 16) + ')', [a, b, 0, 0, c, d, 0, 0, 0, 0, 1, 0, e, f, 0, 1]
    return form, nums


def _tol(p, form):
    """How far a fitted value may be from the measured one, per number."""
    n = form.count('\0')
    if p == 'transform':
        return np.array([5e-4] * 4 + [0.12] * 2) if n == 6 else np.array(([5e-4] * 3 + [2e-6]) * 3 + [0.12] * 3 + [1e-3])
    if p in ('opacity', 'scale'):
        return np.full(n, 3e-3)
    if p.startswith('grid-template'):
        return np.full(n, 1e-3 if 'fr' in form else 0.15)
    if form.startswith('rgba('):
        return np.array([0.8, 0.8, 0.8, 4e-3])
    return np.full(n, 0.15)


def bezier(e, p):
    """CSS cubic-bezier(x1, y1, x2, y2) at progress p."""
    p = np.clip(np.asarray(p, float), 0, 1)
    a, b, c, d = e
    lo, hi = np.zeros_like(p), np.ones_like(p)
    u = p
    for _ in range(14):                              # Newton, kept inside a shrinking bracket: exact enough to differentiate
        x = ((1 - 3 * c + 3 * a) * u + 3 * c - 6 * a) * u * u + 3 * a * u - p
        lo, hi = np.where(x < 0, u, lo), np.where(x < 0, hi, u)
        dx = (3 * (1 - 3 * c + 3 * a) * u + 2 * (3 * c - 6 * a)) * u + 3 * a
        v = u - x / np.where(np.abs(dx) < 1e-9, 1e-9, dx)
        u = np.where((v >= lo) & (v <= hi), v, (lo + hi) / 2)
    return ((1 - 3 * d + 3 * b) * u + 3 * d - 6 * b) * u * u + 3 * b * u


def _family(name, f):
    """GSAP's in / out / inOut versions of one curve."""
    return {f'{name}.in': f, f'{name}.out': lambda p: 1 - f(1 - p),
            f'{name}.inOut': lambda p: np.where(p < .5, f(2 * p) / 2, 1 - f(2 - 2 * p) / 2)}


EASES = {'none': lambda p: p}                                       # the same formulas are in player.js
for _k in (1, 2, 3, 4):
    EASES.update(_family(f'power{_k}', lambda p, k=_k + 1: p ** k))
EASES.update(_family('sine', lambda p: 1 - np.cos(p * np.pi / 2)))
EASES.update(_family('circ', lambda p: 1 - np.sqrt(np.maximum(0, 1 - p * p))))
EASES.update(_family('expo', lambda p: 2 ** (10 * (p - 1)) * p + p ** 6 * (1 - p)))
EASES.update(_family('back', lambda p: p * p * (2.70158 * p - 1.70158)))
CSS = {'ease': (.25, .1, .25, 1), 'ease-in': (.42, 0, 1, 1), 'ease-out': (0, 0, .58, 1), 'ease-in-out': (.42, 0, .58, 1)}
EASES.update({k: (lambda p, e=e: bezier(e, p)) for k, e in CSS.items()})
_seen = {}


def _ease(t, q, tol, done=False):
    """(start, end, curve, reach) of one eased move whose progress q was sampled at times t, or None. The move may
    start and end between two frames, or still be running when it was cut off (reach > 1: it was heading further).
    done: it is known to have come to rest, so it reached its end (at a constant speed the samples cannot tell).
    tol: the progress error that still keeps every number within tolerance. Known curves are tried before free ones."""
    dt, T = t[1] - t[0], t[-1] - t[0]
    key = (len(t), done, tuple(np.round(q, 3)))
    if _seen.get(key) and _seen[key][0] <= tol:
        _, a, b, e, reach = _seen[key]
        return t[0] + a, t[0] + b, e, reach
    x = t - t[0]

    def run(f, a, b):
        v = f(np.clip((x - a) / max(b - a, dt / 2), 0, 1))
        return v / v[-1] if abs(v[-1]) > .5 and not done else v
    lo, hi, got = [-dt, T - 2 * dt], [2 * dt, max(1.6 * T, T + 4 * dt)], []
    rough = sorted(EASES, key=lambda k: min(np.abs(run(EASES[k], 0, m * T) - q).max() for m in (1, 1.25)))[:5]
    for k in rough:
        for m in (1, 1.25):
            r = least_squares(lambda v: run(EASES[k], *v) - q, [0, min(m * T, hi[1])], bounds=(lo, hi), x_scale=dt, max_nfev=25)
            got.append((np.abs(r.fun).max(), *r.x, k))
        if got[-1][0] <= tol * .3 or got[-2][0] <= tol * .3:
            break
    best = min(got, key=lambda g: g[0])
    if best[0] > tol:
        clip = lambda e: (min(1, max(0, e[0])), e[1], min(1, max(0, e[2])), e[3])
        for e0 in ((.25, .1, .25, 1), (.19, 1, .22, 1), (.6, 0, .3, 1)):
            r = least_squares(lambda v: run(lambda p: bezier(clip(v[2:]), p), v[0], v[1]) - q, [0, T, *e0], max_nfev=14, diff_step=1e-3,
                              bounds=(lo + [0, -2, 0, -2], hi + [1, 3, 1, 3]), x_scale=[dt, dt, .1, .1, .1, .1])
            err = np.abs(r.fun).max()
            if err < best[0]:
                best = (err, r.x[0], r.x[1], [round(float(v), 3) for v in clip(r.x[2:])])
            if best[0] <= tol or r.cost > .05:
                break
    if best[0] > tol * 1.05:
        return None
    err, a, b, e = best
    f = EASES[e] if isinstance(e, str) else (lambda p: bezier(e, p))
    end = float(f(np.array([min(1.0, (T - a) / (b - a))]))[0])
    reach = 1 / end if abs(end) > .5 and not done else 1.0
    _seen[key] = (err, a, b, e, reach)
    return t[0] + a, t[0] + b, e, reach


def _lines(t, V, tol):
    """Fewest straight pieces that keep every sample within tolerance (Ramer-Douglas-Peucker)."""
    keep, todo = {0, len(t) - 1}, [(0, len(t) - 1)]
    while todo:
        a, b = todo.pop()
        if b - a < 2:
            continue
        f = ((t[a + 1:b] - t[a]) / (t[b] - t[a]))[:, None]
        e = (np.abs(V[a] + (V[b] - V[a]) * f - V[a + 1:b]) / tol).max(1)
        if e.max() > 1:
            m = a + 1 + int(e.argmax())
            keep.add(m)
            todo += [(a, m), (m, b)]
    return sorted(keep)


def fit_channel(p, series, dt, fine=None, quick=False):
    whole, p = p, p.split('|')[-1]                                  # '::before|transform' is fitted like 'transform'
    return dict(_fit_channel(p, series, dt, fine, quick), p=whole)


def _fit_channel(p, series, dt, fine=None, quick=False):
    """series: one value per frame (strings). Returns the channel the player reads: f = the value's text with its
    numbers taken out, s = moves [start, end, from, to, curve], plus how well it fits."""
    series = _one_zero([_norm(p, v) for v in series])
    if p in STEP or len({_numbers(v)[0] for v in map(lambda v: _norm(p, v), series)}) > 1:
        vals = [_norm(p, v) for v in series]
        split = [_numbers(v) for v in vals]
        if p == 'transform':
            split = [_to3d(*s) for s in split]
        if p in STEP or len({s[0] for s in split}) > 1:
            cut = [0] + [k for k in range(1, len(vals)) if vals[k] != vals[k - 1]]
            return dict(p=p, f=None, v0=vals[0], s=[[k * dt, k * dt, vals[k], vals[k], None] for k in cut], kind='steps')
    else:
        split = [_numbers(_norm(p, v)) for v in series]
    form, V, t = split[0][0], np.array([s[1] for s in split]), np.arange(len(series)) * dt
    tol = _tol(p, form) if p[:2] != '--' else np.maximum(np.ptp(V, axis=0) * (fine or 1e-3), 1e-6 if fine is None else 1e-9)      # a variable can mean anything
    if len(tol) != V.shape[1]:
        tol = np.full(V.shape[1], 0.15)
    still = (np.abs(np.diff(V, axis=0)) <= tol * 0.02).all(1)          # still[k]: nothing changed from k to k + 1
    s, kinds, k, F = [], [], 0, len(V)
    while k < F - 1:
        if still[k]:
            k += 1
            continue
        j = k
        while j < F - 1 and not (still[j] and still[min(j + 1, F - 2)]):
            j += 1
        a, b = V[k], V[j]
        move, d = None, b - a
        if (np.abs(d) > tol).any() and j - k >= 3 and not quick:
            q = ((V[k:j + 1] - a) @ (d / tol ** 2)) / float((d / tol) @ (d / tol))
            off = (np.abs(a + q[:, None] * d - V[k:j + 1]) / tol).max()
            if off <= 1:
                move = _ease(t[k:j + 1], q, 1.0 / float((np.abs(d) / tol).max()), j < F - 1)
        if move:
            s.append([round(move[0], 2), round(move[1], 2), a.tolist(), (a + d * move[3]).round(9 if fine else 5).tolist(), move[2]])
            kinds.append('eased')
        else:
            cut = _lines(t[k:j + 1], V[k:j + 1], tol)
            s += [[t[k + m], t[k + n], V[k + m].tolist(), V[k + n].tolist(), None] for m, n in zip(cut, cut[1:])]
            kinds.append('traced')
        k = j
    if not s:
        s = [[0, 0, V[0].tolist(), V[0].tolist(), None]]
    return dict(p=p, f=form, s=s, kind='eased' if kinds and set(kinds) == {'eased'} else 'traced')


def fit(bundle):
    """Every change `watch.js` saw, as channels."""
    W = json.loads(Path(bundle, 'watch.json').read_text(encoding='utf-8'))
    man = json.loads(Path(bundle, 'manifest.json').read_text(encoding='utf-8'))
    F, dt = len(W['frames']), 1000.0 / man['clock']['fps']
    series = {}
    for i, fr in enumerate(W['frames']):
        for id, p, v, before in fr['ch']:
            series.setdefault((id, p), [(0, before)]).append((i, v))
    ch = []
    for (id, p), pts in series.items():
        vals, k = [], 0
        for i in range(F):
            while k + 1 < len(pts) and pts[k + 1][0] <= i:
                k += 1
            vals.append(pts[k][1])
        ch.append(dict(id=id, **fit_channel(p, vals, dt)))
    gl, W['uncopied'] = glmotion.fit(bundle, F, dt)
    for id, _ in W['uncopied']:                                     # not copied, so not to be judged either
        for fr in W['frames']:
            if str(id) in fr['box']:
                x, y, w, h = fr['box'][str(id)]
                fr['live'].append([round(x), round(y), round(x + w), round(y + h)])
    return dict(dt=dt, scroll=[fr['scroll'][1] for fr in W['frames']], ch=ch, pins=[],
                show={}, **(dict(gl=gl) if gl else {})), W


def missing(W, size):
    """Canvases that are not in our copy: [[id, the share of the picture they fill at most, %, why], ...], the largest first."""
    out = []
    for id, why in W['uncopied']:
        seen = [fr['box'][str(id)] for fr in W['frames'] if str(id) in fr['box']]
        part = lambda x, y, w, h: max(0, min(size[0], x + w) - max(0, x)) * max(0, min(size[1], y + h) - max(0, y))
        out.append([id, round(100 * max((part(*b) for b in seen), default=0) / (size[0] * size[1])), why])
    return sorted(out, key=lambda m: -m[1])


def _page(still, M):
    js = Path(HERE, 'player.js').read_text(encoding='utf-8').replace('/*MOTION*/', json.dumps(M, separators=(',', ':')).replace('</', '<\\/'))
    k = still.rfind('</body>')
    return still[:k] + f'<script>{js}</script>' + still[k:] if k >= 0 else still + f'<script>{js}</script>'


def compare(ref, test, live, step=1):
    """Per frame: how much of the picture differs visibly (over 24 of 255), leaving out video and canvas areas."""
    def one(i):
        a, b = (cv2.imread(os.path.join(d, 'frames', f'{i:06d}.png')) for d in (ref, test))
        d = cv2.absdiff(a, b).max(2) > 24
        m = np.ones(d.shape, bool)
        for x0, y0, x1, y1 in live[i]:
            m[max(0, y0):max(0, y1), max(0, x0):max(0, x1)] = False
        return 100.0 * float((d & m).sum()) / max(1, int(m.sum())), 100.0 * float(m.mean())
    with ThreadPoolExecutor(6) as pool:
        out, cover = zip(*pool.map(one, range(0, len(live), step)))
    out, cover = list(out), list(cover)
    return out, cover


def wrong_places(ref, test, live, cell=30):
    """Per frame: how much of the page has something visibly wrong on it, %, and where: [share, [[x, y, w, h], ...]].
    The share of differing pixels hides this: a wrong dark panel on a dark page is few pixels, but a person sees it at once.
    A pixel is wrong when nothing like it is within one pixel, so words a fraction of a pixel off do not count."""
    near = np.ones((3, 3), np.uint8)

    def count(m):
        H, W = m.shape
        return np.add.reduceat(np.add.reduceat(m.astype(np.int32), range(0, H, cell), 0), range(0, W, cell), 1)

    def one(i):
        a, b = (cv2.imread(os.path.join(d, 'frames', f'{i:06d}.png')) for d in (ref, test))
        d = np.maximum.reduce([cv2.subtract(p, cv2.dilate(q, near)) for p, q in ((a, b), (b, a))] +
                              [cv2.subtract(cv2.erode(q, near), p) for p, q in ((a, b), (b, a))]).max(2) > 24
        m = np.ones(d.shape, bool)
        for x0, y0, x1, y1 in live[i]:
            m[max(0, y0):max(0, y1), max(0, x0):max(0, x1)] = False
        seen, bad = count(m), count(d & m)
        on = (bad > .02 * cell * cell).astype(np.uint8)
        n, lab = cv2.connectedComponents(cv2.dilate(on, near))
        at = []
        for k in range(1, n):
            y, x = np.nonzero((lab == k) & (on > 0))
            x0, y0 = int(x.min()) * cell, int(y.min()) * cell
            at.append((len(x), [x0, y0, min(d.shape[1], (int(x.max()) + 1) * cell) - x0, min(d.shape[0], (int(y.max()) + 1) * cell) - y0]))
        return [round(100.0 * float(on.sum()) / max(1, int((seen > 0).sum())), 1), [v for _, v in sorted(at, reverse=True)[:6]]]
    with ThreadPoolExecutor(6) as pool:
        return list(pool.map(one, range(len(live))))


def compare_canvas(ref, test, W, id):
    """One canvas on its own, so that it cannot hide in the score of a big quiet page: per frame, how many of the
    pixels it lit (it or ours) differ visibly. None where it is out of sight."""
    def one(i):
        box = W['frames'][i]['box'].get(str(id))
        if not box:
            return None
        x, y, w, h = (int(round(v)) for v in box)
        a, b = (cv2.imread(os.path.join(d, 'frames', f'{i:06d}.png'))[max(0, y):max(0, y + h), max(0, x):max(0, x + w)] for d in (ref, test))
        if not a.size:
            return None
        ground = np.median(a.reshape(-1, 3)[::7], axis=0)
        lit = (np.abs(a - ground).max(2) > 24) | (np.abs(b - ground).max(2) > 24)
        return round(100.0 * float((cv2.absdiff(a, b).max(2) > 24).sum()) / max(1, int(lit.sum())), 3)
    with ThreadPoolExecutor(6) as pool:
        return list(pool.map(one, range(len(W['frames']))))


def misplaced(W, O, px=1.5):
    """Elements that sit somewhere else in our version: [id, worst distance, frame], the outermost ones first."""
    worst = {}
    for f, (a, b) in enumerate(zip(W['frames'], O['frames'])):
        ours = {O['mk'][int(k)]: v for k, v in b['box'].items()}
        for k, r in a['box'].items():
            q = ours.get(int(k))
            d = max(abs(x - y) for x, y in zip(r, q)) if q else 999.0
            if d > max(px, worst.get(int(k), (0, 0))[0]):
                worst[int(k)] = (round(d, 1), f)
    up = [n[3] for n in W['names']]
    top = [k for k in worst if up[k] not in worst or worst[up[k]][0] < worst[k][0] * .5]
    return sorted(([k, *worst[k]] for k in top), key=lambda v: -v[1])[:20]


def scroll_inputs(seconds, fps, scroll, start=1.6, size=(1440, 900), glide=False):
    """Wheel events like a person's: nothing until the page has settled, then notches of 100 px. `glide`: like a trackpad
    instead, a few px every frame. A page that does not smooth its own scrolling jumps from notch to notch otherwise."""
    ev = [dict(frame=0, type='pointermove', x=size[0] // 2, y=size[1] // 2)]
    if glide:
        a, b = int(start * fps), int((seconds - .4) * fps)
        soft = min(.12, 6 / max(b - a, 1))
        at = [scroll * (u * u / (2 * soft) if u < soft else u - soft / 2 if u < 1 - soft else 1 - soft - (1 - u) ** 2 / (2 * soft)) / (1 - soft)
              for u in ((i - a) / max(b - a, 1) for i in range(a, b + 1))]
        return follow_scroll([0] * a + at, size)
    n, first, last = int(round(scroll / 100)), int(start * fps), int((seconds - 0.8) * fps)
    for k in range(n):
        ev.append(dict(frame=first + int(round(k * max(1, last - first) / max(1, n))), type='wheel', x=size[0] // 2, y=size[1] // 2,
                       deltaX=0, deltaY=100, deltaMode=0))
    return ev


def follow_scroll(places, size=(1440, 900)):
    """Wheel events that take the page to these scroll positions, one per frame."""
    ev, now = [dict(frame=0, type='pointermove', x=size[0] // 2, y=size[1] // 2)], 0
    for i, y in enumerate(places):
        d = int(round(y)) - now
        if d:
            ev.append(dict(frame=i, type='wheel', x=size[0] // 2, y=size[1] // 2, deltaX=0, deltaY=d, deltaMode=0))
            now += d
    return ev


def recreate(url, out, seconds=5.0, scroll=1500, fps=30, size=(1440, 900), start=1.6, say=lambda text, frac: None, gpu=None, enter='auto'):
    """Record, fit, rebuild and compare. Returns the summary that is also written to out/result.json. `enter`: the words on
    the button a site waits behind; 'auto' finds the usual ones; None presses nothing."""
    ref, test = os.path.join(out, 'original'), os.path.join(out, 'ours')
    say('Recording the site', 0.05)
    record_page(url, ref, fps=fps, frame_count=int(seconds * fps), viewport=size, collect_hints=False, watch=True, gpu=gpu, enter=enter,
                inputs=scroll_inputs(seconds, fps, scroll, start, size))
    say('Working out how everything moves', 0.4)
    M, W = fit(ref)
    still = Path(ref, 'still.html').read_text(encoding='utf-8')
    path = os.path.join(out, 'page.html')
    # The copy starts from the page's last state. Whatever the site's scripts or CSS animations had set by then
    # and the bare copy does not reproduce is pinned to the value the original showed.
    say('Rebuilding the page without its scripts', 0.5)
    Path(path).write_text(_page(still, dict(M, hold=1)), encoding='utf-8')
    probe = os.path.join(out, 'probe')
    replay_bundle(ref, probe, override=dict(kind='document', path=path), collect_hints=False, watch=True, frame_limit=1, inputs=[])
    moved = {(c['id'], c['p']) for c in M['ch']}
    M['pins'], M['show'] = _pins(W, probe, moved)
    glmotion.settle(path, M, gpu=gpu)
    Path(path).write_text(_page(still, M), encoding='utf-8')
    say('Playing our version', 0.6)
    replay_bundle(ref, test, override=dict(kind='document', path=path), collect_hints=False, watch=True, inputs=[])
    say('Comparing it with the original', 0.92)
    off, cover = compare(ref, test, [f['live'] for f in W['frames']])
    wrong = wrong_places(ref, test, [f['live'] for f in W['frames']])
    astray = misplaced(W, json.loads(Path(test, 'watch.json').read_text(encoding='utf-8')))
    canvas = []
    for c in M.get('gl', {}).get('canvases', []):
        v = compare_canvas(ref, test, W, c['id'])
        s = [x for x in v if x is not None]
        canvas.append(dict(id=c['id'], points=c['points'], note=c.get('note'), held=glmotion.held(c), off=v, off_median=round(float(np.median(s)), 2) if s else None, off_worst=max(s) if s else None))
    r = dict(url=url, canvas=canvas, uncopied=W['uncopied'], frames=len(off), fps=fps, off=[round(v, 3) for v in off], off_median=round(float(np.median(off)), 2),
             off_worst=round(max(off), 2), worst_frame=int(np.argmax(off)), checked=round(float(np.mean(cover)), 1),
             channels=len(M['ch']), eased=sum(c['kind'] == 'eased' for c in M['ch']), traced=sum(c['kind'] == 'traced' for c in M['ch']), astray=astray, wrong=wrong,
             missing=missing(W, size), entered=W.get('entered'), waits=W.get('waits'))
    Path(out, 'result.json').write_text(json.dumps(r), encoding='utf-8')
    Path(out, 'motion.json').write_text(json.dumps(dict(M, names=W['names'])), encoding='utf-8')
    return r


def _pins(W, probe, moved):
    P = json.loads(Path(probe, 'watch.json').read_text(encoding='utf-8'))
    back = P['mk']
    pins, show = [], {}
    for k, id in enumerate(back):
        if id is None or P['last'][k] is None:
            continue
        want, got = W['last'][id], P['last'][k]
        for p, v in want.items():
            if p in ('#text', '#shadow', 'pointer-events') or p[0] == ':' or (id, p) in moved or v == got.get(p):
                continue
            if v != 'inherit' or got.get(p) is not None:
                pins.append([id, p, v])
    return pins, show


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('url')
    ap.add_argument('out')
    ap.add_argument('--seconds', type=float, default=5)
    ap.add_argument('--scroll', type=int, default=1500, help='how far to scroll, px')
    ap.add_argument('--start', type=float, default=1.6, help='when to start scrolling, s')
    ap.add_argument('--fps', type=int, default=30)
    ap.add_argument('--gpu', action='store_true', default=None, help='draw with the graphics card: for sites that refuse to run without one, and for heavy scenes')
    ap.add_argument('--enter', default='auto', help='the words on the button the site waits behind (the usual ones are found without this)')
    ap.add_argument('--no-enter', dest='enter', action='store_const', const=None, help='press nothing')
    o = ap.parse_args()
    import time
    t0 = time.time()
    r = recreate(o.url, o.out, o.seconds, o.scroll, o.fps, start=o.start, gpu=o.gpu, enter=o.enter, say=lambda t, f: print(f'{time.time() - t0:5.0f}s {t}', flush=True))
    print(f'{time.time() - t0:5.0f}s', {k: v for k, v in r.items() if k not in ('off', 'wrong')}, file=sys.stdout)
    if r['entered']:
        print(f"Pressed '{r['entered']['text']}' to get in, at {r['entered']['frame'] / r['fps']:.1f} s")
    if r['waits']:
        print(f"The site waits behind a button '{r['waits']}' that was not pressed: more --seconds, or --enter \"{r['waits']}\" if you want it pressed")
    for _, part, why in r['missing']:
        print(f'MISSING in our copy: a canvas that fills up to {part}% of the picture ({why})')
    if r['checked'] < 95:
        print(f"Only {r['checked']}% of the picture could be compared, the numbers above say nothing about the rest")


if __name__ == '__main__':
    main()
