"""Study a reference: what happens when, how it moves, what it looks like, how it sounds. Pictures for the eye, numbers for the hand.

    python -m motiontrack.eyes.study https://youtu.be/... out/
"""
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .ears import listen
from .source import Source


# ---------------------------------------------------------------- measuring
def pairs(V):
    """How the whole picture moves from each frame to the next: N x 5 (dx, dy in shares of the width, scale, turn in degrees, share of points that agree)."""
    h, w = V.shape[1:3]
    G = [cv2.cvtColor(f, cv2.COLOR_RGB2GRAY) for f in V]

    def one(i):
        p = cv2.goodFeaturesToTrack(G[i], 120, .01, 5)
        if p is None or len(p) < 6:
            return 0, 0, 1, 0, 0
        q, ok, _ = cv2.calcOpticalFlowPyrLK(G[i], G[i + 1], p, None, winSize=(21, 21), maxLevel=3)
        back, ok2, _ = cv2.calcOpticalFlowPyrLK(G[i + 1], G[i], q, None, winSize=(21, 21), maxLevel=3)
        k = (ok[:, 0] & ok2[:, 0]).astype(bool) & (np.abs(back - p).max((1, 2)) < 1)
        if k.sum() < 6:
            return 0, 0, 1, 0, 0
        M, inl = cv2.estimateAffinePartial2D(p[k], q[k], ransacReprojThreshold=.6)
        if M is None:
            return 0, 0, 1, 0, 0
        s, r = np.hypot(M[0, 0], M[1, 0]), np.degrees(np.arctan2(M[1, 0], M[0, 0]))
        c = M @ [w / 2, h / 2, 1] - [w / 2, h / 2]
        return c[0] / w, c[1] / w, s, r, inl.sum() / len(p)
    with ThreadPoolExecutor(8) as ex:
        return np.array(list(ex.map(one, range(len(V) - 1))) or [[0, 0, 1, 0, 0]])


def ground(f):
    """The colour of the edge of a picture, and how even that edge is (0..1)."""
    e = np.concatenate([f[:3].reshape(-1, 3), f[-3:].reshape(-1, 3), f[:, :3].reshape(-1, 3), f[:, -3:].reshape(-1, 3)]).astype(int)
    m = np.median(e, 0)
    return m, float((np.abs(e - m).max(1) < 14).mean())


def novelty(V, k):
    """0 = the same things are in the picture k frames before and after, 1 = everything has been replaced."""
    with ThreadPoolExecutor(8) as ex:
        S = np.stack(list(ex.map(lambda f: cv2.resize(f, (64, 36), interpolation=cv2.INTER_AREA), V))).astype(np.float32)
        F = np.stack(list(ex.map(lambda f: cv2.resize(f, (160, 90), interpolation=cv2.INTER_AREA), V))).astype(np.float32)
    E = np.concatenate([V[:, :3].reshape(len(V), -1, 3), V[:, -3:].reshape(len(V), -1, 3), V[:, :, :3].reshape(len(V), -1, 3), V[:, :, -3:].reshape(len(V), -1, 3)], 1)[:, ::3]
    B = np.median(E, 1).astype(np.float32)
    clean = lambda x: np.maximum(0, x.sum(-1) - 12)                  # a word on white is small, but it is all there is: count only what is really there
    C = clean(np.abs(S - B[:, None, None]))                          # what stands out from its ground
    n = len(V)
    a, b = np.clip(np.arange(n) - k, 0, n - 1), np.clip(np.arange(n) + k, 0, n - 1)
    d = clean(np.abs(S[a] - S[b])).sum((1, 2))
    own = C[a].sum((1, 2)) + C[b].sum((1, 2)) + np.abs(B[a] - B[b]).sum(1) * 36 * 64 + 1500
    N = np.clip(d / own, 0, 1)
    # one small word swapped for another in the same place: too fine for the coarse picture, but it happens in one frame while everything else rests
    ink = clean(np.abs(F - B[:, None, None])).sum((1, 2))
    one = np.concatenate([[0], clean(np.abs(np.diff(F, axis=0))).sum((1, 2))])
    for i in range(2, n - 2):
        near = np.concatenate([one[max(1, i - k):i], one[i + 1:i + 1 + k]])
        if one[i] > .25 * (ink[i - 1] + ink[i] + 1500) and one[i] > 4 * np.median(near):
            N[i] = max(N[i], .8)
    return N


def peaks(x, least, gap):
    i = [k for k in range(len(x)) if x[k] >= least and x[k] == x[max(0, k - gap):k + gap + 1].max()]
    return [k for j, k in enumerate(i) if j == 0 or k - i[j - 1] > gap // 2]


def colours(V, n=6):
    X = V[::max(1, len(V) // 60), ::4, ::4].reshape(-1, 3)
    L = cv2.cvtColor(X[None], cv2.COLOR_RGB2LAB)[0].astype(np.float32)
    cv2.setRNGSeed(1)
    _, lab, c = cv2.kmeans(L, n, None, (3, 30, .5), 2, cv2.KMEANS_PP_CENTERS)
    out = []
    for k in np.argsort(-np.bincount(lab[:, 0], minlength=n)):
        q = X[lab[:, 0] == k]
        if len(q):
            out.append((hexa(np.median(q, 0)), round(len(q) / len(X), 3)))
    return out


hexa = lambda c: '#%02x%02x%02x' % tuple(int(round(v)) for v in c)


def feel(v):
    """The speed inside a shot in words: when most of the movement happens."""
    s = v.sum()
    if s < 1e-6:
        return 'still'
    a, b, c = (q.sum() / s for q in np.array_split(v, 3))
    return 'even' if max(a, b, c) < .45 else 'fast in, then glides' if a == max(a, b, c) and c < .3 else 'fast in and fast out' if b < .26 else 'speeds up into the end' if c == max(a, b, c) else 'most in the middle' if b == max(a, b, c) else 'slows down'


def study(src, first=0., last=None):
    """Everything as numbers. `src` is an open Source."""
    T, V = src.all(320, first, last)
    fps = (len(T) - 1) / max(1e-6, T[-1] - T[0]) if len(T) > 1 else src.fps
    n = len(V)
    I = V.astype(np.int16)
    e = np.array([0.] + [float(np.abs(I[i] - I[i - 1]).mean()) for i in range(1, n)]) * fps / 30      # change per 1/30 s, 0..255
    P = np.vstack([[0, 0, 1, 0, 0], pairs(V)]) if n > 1 else np.array([[0, 0, 1, 0, 0.]])
    k = max(1, round(.12 * fps))
    N = novelty(V, k)
    cut = [i for i in peaks(N, .55, max(2, round(.22 * fps))) if i > k // 2 and i < n - 1 - k // 2]
    # move each mark onto the frame where most changes
    cut = sorted({max(range(max(1, i - k), min(n - 1, i + k) + 1), key=lambda j: e[j]) for i in cut})
    ear = src.sound()
    ear = listen(ear[int(first * 48000):int((last or src.dur) * 48000)]) if ear is not None and len(ear) > 48000 else None
    b = ear and ear['beat']

    def near(t):                                                    # distance to the nearest half beat, in ms
        if not b:
            return None
        h = 30 / b['bpm']
        x = (t - first - b['first']) / h
        return round((x - round(x)) * h * 1000)
    moves = lambda i, j: (P[i:j, 0].sum(), P[i:j, 1].sum(), float(np.prod(P[i:j, 2])), P[i:j, 3].sum(), float(np.median(P[i:j, 4])) if j > i else 0)
    changes = []
    for i in cut:
        d = np.abs(I[min(n - 1, i + k)] - I[max(0, i - k)]).max(-1) > 18           # what is different after it
        a, z = max(1, i - 2 * k), min(n, i + 2 * k + 1)
        w = e[a:z]
        one = e[i] / max(1e-6, w.sum())
        run = np.flatnonzero(w > .2 * w.max())
        out, inn = moves(max(1, i - k), i), moves(i + 1, min(n, i + 1 + k))
        g0, g1 = ground(V[max(0, i - k)]), ground(V[min(n - 1, i + k)])
        c = {'t': round(float(T[i]), 3), 'frames': int(run[-1] - run[0] + 1), 'kind': None, 'off_beat_ms': near(T[i]),
             'out': dict(zip(('dx', 'dy', 'scale', 'turn'), (round(float(v), 3) for v in out[:4]))) if out[4] > .3 else None,
             'in': dict(zip(('dx', 'dy', 'scale', 'turn'), (round(float(v), 3) for v in inn[:4]))) if inn[4] > .3 else None,
             'ground': [hexa(g0[0]), hexa(g1[0])]}
        m = [q for q in (c['out'], c['in']) if q]
        sl = max((max(abs(q['dx']), abs(q['dy'])) for q in m), default=0)
        zo = max(m, key=lambda q: abs(np.log(max(.01, q['scale']))), default=None)
        c['kind'] = 'hard cut' if one > .62 and sl < .03 else 'whip' if sl > .12 else ('zoom in' if zo['scale'] > 1 else 'zoom out') if zo and abs(np.log(max(.01, zo['scale']))) > .06 else 'fade or morph' if d.mean() > .5 and c['frames'] > .2 * fps else 'new content' if d.mean() > .5 else 'something new in the same picture'
        c['share'] = round(float(d.mean()), 2)
        changes.append(c)
    edges = [0] + cut + [n]
    shots = []
    for q, (i, j) in enumerate(zip(edges, edges[1:])):
        if j - i < 2:
            continue
        a, z = i + int(.25 * (j - i)), j - int(.15 * (j - i))
        s = np.convolve(e, np.ones(3) / 3, 'same')
        # the picture that says most: calm, and with everything already in it
        full = np.array([np.abs(I[x, ::6, ::6] - ground(V[x])[0]).mean() for x in range(a, max(a + 1, z))])
        best = a + int(np.argmax(full / (full.max() + 1e-6) - .5 * s[a:max(a + 1, z)] / (s[i:j].max() + 1e-6)))
        # the whole picture as one thing: only over the longest stretch where most points agree
        ok, stretch, at = P[i + 1:j, 4] > .5, (0, 0), 0
        for x in range(len(ok) + 1):
            if x == len(ok) or not ok[x]:
                stretch, at = max(stretch, (x - at, at)), x + 1
        m = moves(i + 1 + stretch[1], i + 1 + sum(stretch)) if stretch[0] > .25 * fps else (0, 0, 1, 0, 0)
        ev = [x for x in peaks(e[i:j], max(1.5 * np.median(e[i:j]), .5), max(2, round(.1 * fps))) if x > 2 and x < j - i - 2]
        g = ground(V[best])
        shots.append({'n': len(shots) + 1, 'from': round(float(T[i]), 3), 'to': round(float(T[j - 1] + 1 / fps), 3), 'see': [round(float(T[best]), 3)] if T[j - 1] - T[i] < 3.2 else [round(float(T[min(n - 1, i + int((x + .7) / k3 * (j - i)))]), 3) for k3 in [min(8, int((T[j - 1] - T[i]) / 1.6))] for x in range(k3)], 'ground': hexa(g[0]) if g[1] > .6 else None,
                      'moves': round(float(np.median(e[i + 1:j])), 2), 'feel': feel(e[i + 1:j]),
                      'camera': {'dx': round(float(m[0]), 3), 'dy': round(float(m[1]), 3), 'scale': round(m[2], 3), 'turn': round(float(m[3]), 1), 'over': round(stretch[0] / fps, 2)} if m[4] > .5 else None,
                      'arrivals': [round(float(T[i + x]), 2) for x in ev]})
    d30 = e[1:]
    r = {'what': src.what, 'w': src.w, 'h': src.h, 'fps': round(src.fps, 3), 'seconds': round(float(src.dur), 2), 'read': [round(first, 2), round(float(T[-1] + 1 / fps), 2)],
         'movement': {'median': round(float(np.median(d30)), 2), 'busy': round(float(np.percentile(d30, 90)), 2), 'still': round(float((d30 < .03).mean()), 3)} if n > 1 else None,
         'colours': colours(V), 'shots': shots, 'changes': changes, 'sound': ear,
         'curve': {'step': round(1 / fps, 5), 'change': [round(float(v), 2) for v in e], 'scale': [round(float(v), 4) for v in P[:, 2]], 'dx': [round(float(v), 4) for v in P[:, 0]], 'dy': [round(float(v), 4) for v in P[:, 1]]}}
    return r, T, V


# ---------------------------------------------------------------- pictures
def _font(s):
    for f in ('C:/Windows/Fonts/segoeuib.ttf', '/System/Library/Fonts/Helvetica.ttc', '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'):
        if Path(f).exists():
            return ImageFont.truetype(f, s)
    return ImageFont.load_default()


def tile(pics, labels, cols, width, gap=4):
    """Pictures in a grid, each with its label above it: nothing of the picture is hidden."""
    pics = [Image.fromarray(p) for p in pics]
    h = max(round(width * p.height / p.width) for p in pics)
    rows = -(-len(pics) // cols)
    f = _font(max(12, min(22, width // 26)))
    top = f.size + 8 if any(labels) else 0
    im = Image.new('RGB', (cols * (width + gap) - gap, rows * (h + top + gap) - gap), '#3a3a3e')
    d = ImageDraw.Draw(im)
    for i, (p, s) in enumerate(zip(pics, labels)):
        q = p.resize((width, round(width * p.height / p.width)), Image.LANCZOS)
        x, y = i % cols * (width + gap), i // cols * (h + top + gap)
        if s:
            d.text((x + 5, y + 1), s, fill='#ffe14a', font=f)
        im.paste(q, (x, y + top))
    return im


def boards(src, r, T, V, most=30):
    """The story (one good picture per shot) and every change in seven pictures. Returns [(name, image)]."""
    S = r['shots']
    if len(S) > most:                                               # too many to show: the longest ones
        S = sorted(sorted(S, key=lambda s: s['from'] - s['to'])[:most], key=lambda s: s['from'])
    see = [(s['n'], t) for s in S for t in s['see']][:42]
    cols = 2 if len(see) <= 4 else 3 if len(see) <= 9 else 4 if len(see) <= 16 else 5 if len(see) <= 30 else 6
    tall = src.h > src.w
    cols = min(cols * 2, 8) if tall else cols
    width = 2000 // cols
    out = [('story', tile(src.at([t for _, t in see], min(width * 2, src.w)), [f"{q}  {t:.2f}s" for q, t in see], cols, width))]
    rows = 16 if not tall else 6
    C = r['changes'] if len(r['changes']) <= 3 * rows else sorted(sorted(r['changes'], key=lambda c: -c['frames'])[:3 * rows], key=lambda c: c['t'])
    for p in range(0, len(C), rows):
        pics, lab = [], []
        for c in C[p:p + rows]:
            span = min(.45, max(.13, .75 * c['frames'] / max(1, r['fps'])))
            for q in np.linspace(-span, span, 7):
                i = int(np.argmin(np.abs(T - (c['t'] + q))))
                pics.append(V[i])
                lab.append(f"{T[i]:.2f}" + (f" {c['kind']}" if abs(q) < 1e-9 else ''))
        out.append((f'changes{p // rows + 1}', tile(pics, lab, 7, 270 if not tall else 150, 3)))
    return out


def tell(r):
    """The study in few words, for whoever is going to make something from it."""
    m, s = r['movement'] or {}, r['sound']
    L = [f"{r['what']}: {r['w']}x{r['h']}, {r['fps']:g} fps, {r['seconds']} s" + (f" (read {r['read'][0]}-{r['read'][1]})" if r['read'][1] - r['read'][0] < r['seconds'] - .5 else '')]
    d = [q['to'] - q['from'] for q in r['shots']]
    if m:
        L.append(f"{len(d)} shots, usually {np.median(d):.1f} s ({min(d):.1f}-{max(d):.1f}). Movement {m['median']} (busy moments {m['busy']}), completely still {m['still']:.0%} of the time.")
    if s:
        b = s['beat']
        near = [abs(c['off_beat_ms']) for c in r['changes'] if c['off_beat_ms'] is not None]
        L.append((f"Sound: {b['bpm']} BPM, first beat {b['first']} s, {sum(x <= 50 for x in near)} of {len(near)} changes land within 50 ms of a half beat (chance alone: {min(1, .1 / (30 / b['bpm'])) * len(near):.0f}). " if b else 'Sound: no steady beat. ') + f"Loudness {s['loud']} LUFS, octaves 31 Hz-8 kHz {s['balance']}." + (' Level turns: ' + ', '.join(f"{t}s {v:+g} dB" for t, v in s['turns'][:12]) + '.' if s['turns'] else ''))
        big = [h for h in s['hits'] if h[1] > .55]
        L.append('Strongest hits: ' + ' '.join(f'{t}({k})' for t, _, k in big[:40]))
    L.append('Colours: ' + ' '.join(f'{c} {p:.0%}' for c, p in r['colours']))
    ch = {c['t']: c for c in r['changes']}
    for q in r['shots']:
        c = ch.get(q['from'])
        if c:
            f = lambda k: c[k] and ' '.join(f'{n} {v:+.2f}' if n != 'scale' else f'scale {v:.2f}' for n, v in c[k].items() if (abs(v - 1) > .02 if n == 'scale' else abs(v) > (.5 if n == 'turn' else .01)))
            L.append(f"   -> {c['t']:.2f} {c['kind']}, {c['frames']} frames" + (f", {c['off_beat_ms']:+d} ms from the beat" if c['off_beat_ms'] is not None else '') + (f"; leaving: {f('out')}" if c['out'] and f('out') else '') + (f"; arriving: {f('in')}" if c['in'] and f('in') else '') + (f"; ground {c['ground'][0]} to {c['ground'][1]}" if np.abs(np.array(rgb(c['ground'][0])) - rgb(c['ground'][1])).max() > 24 else ''))
        k = q['camera']
        L.append(f"{q['n']:>2}  {q['from']:.2f}-{q['to']:.2f}  {q['feel']}, movement {q['moves']}" + (f", as a whole over {k['over']} s: scale {k['scale']:.2f}, shift {k['dx']:+.2f} {k['dy']:+.2f}" + (f", turn {k['turn']:+.0f}" if abs(k['turn']) > 1 else '') if k and (abs(k['scale'] - 1) > .02 or abs(k['dx']) + abs(k['dy']) > .02) else '') + (f", ground {q['ground']}" if q['ground'] else ', full picture') + (', things arrive at ' + ' '.join(f'{a:g}' for a in q['arrivals'][:12]) if q['arrivals'] else ''))
    return '\n'.join(L)


rgb = lambda s: [int(s[i:i + 2], 16) for i in (1, 3, 5)]


def name(what):
    return re.sub(r'\W+', '_', str(what).split('//')[-1])[-50:].strip('_')


def run(what, out=None, first=0., last=None, **k):
    """Study `what`, save study.json and the boards in `out`. Returns (text, [picture paths], study)."""
    t = time.time()
    out = Path(out or 'motionk_studies/' + name(getattr(what, 'what', what)))
    out.mkdir(parents=True, exist_ok=True)
    s = what if isinstance(what, Source) else Source(what, **k)
    try:
        if last is None and s.dur - first > 180:                     # an hour of video is not one study
            last = first + 180
        r, T, V = study(s, first, last)
        pics = []
        for n, im in boards(s, r, T, V):
            p = out / f'{n}.png'
            im.save(p)
            pics.append(str(p))
        if r['sound']:
            from .ears import board
            p = out / 'sound.png'
            board(s.sound()[int(first * 48000):int((last or s.dur) * 48000)], [c['t'] for c in r['changes']], first).save(p)
            pics.append(str(p))
    finally:
        if s is not what:
            s.close()
    r['took'] = round(time.time() - t, 1)
    (out / 'study.json').write_text(json.dumps(r), encoding='utf-8')
    return tell(r) + (f"\nOnly the first {last - first:.0f} s were read; ask for another part with first/last." if last and last < r['seconds'] - 1 else '') + f"\nEvery number: {out / 'study.json'} (took {r['took']} s)", pics, r


if __name__ == '__main__':
    a = sys.argv[1:]
    text, pics, _ = run(a[0], a[1] if len(a) > 1 else None, *(float(x) for x in a[2:4]))
    print(text, *pics, sep='\n')
