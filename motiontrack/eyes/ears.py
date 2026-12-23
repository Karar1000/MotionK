"""What a sound does over time: beat, hits, loudness, build-ups."""
import numpy as np

from motiontrack.film import sound as _s

SR = 48000


def _flux(x):
    n, hop = 2048, 480
    x = np.concatenate([np.zeros(n // 2), x, np.zeros(n)])
    k = (len(x) - n) // hop
    S = np.abs(np.fft.rfft(np.lib.stride_tricks.sliding_window_view(x, n)[::hop][:k] * np.hanning(n), axis=1))
    f = np.fft.rfftfreq(n, 1 / SR)
    L = np.log1p(200 * S / (S.max() + 1e-9))
    up = np.maximum(0, np.diff(L, axis=0, prepend=L[:1]))
    b = [(20, 150), (150, 2500), (2500, 16000)]
    return np.stack([up[:, (f >= lo) & (f < hi)].mean(1) for lo, hi in b], 1), S, f


def beat(o, lo=70, hi=180):
    """Tempo and first beat from an onset curve at 100 values a second. `sure` is how much better the beat fits than chance."""
    o = np.maximum(0, o - np.convolve(o, np.ones(51) / 51, 'same'))
    if len(o) < 300 or o.max() < 1e-6:
        return None
    best, all_ = None, []
    t = np.arange(len(o)) / 100
    s = np.convolve(o, np.hanning(7) / np.hanning(7).sum(), 'same')
    for bpm in np.arange(lo, hi, .1):
        p = np.exp(-2j * np.pi * t * bpm / 60)
        a, a2 = (s * p).sum(), (s * p * p).sum()
        v = (abs(a) + .5 * abs(a2)) / s.sum() * np.exp(-.5 * (np.log2(bpm / 120) / .9) ** 2)
        all_.append(v)
        if best is None or v > best[0]:
            best = v, bpm, a
    v, bpm, a = best
    return {'bpm': round(float(bpm), 1), 'first': round(float((-np.angle(a) / (2 * np.pi)) % 1 * 60 / bpm), 3), 'sure': round(float(v / (np.median(all_) + 1e-9)), 1)}


def listen(x):
    F, S, f = _flux(x.mean(1))
    o = F @ np.array([1.2, 1., .8])
    b = beat(o)
    m = np.convolve(o, np.ones(41) / 41, 'same')
    sd = o.std()
    hits = []
    for i in range(3, len(o) - 3):
        if o[i] == o[max(0, i - 7):i + 8].max() and o[i] > m[i] + 1.1 * sd:
            k = F[max(0, i - 1):i + 2].max(0) * [1.2, 1, .8]
            hits.append((round(i / 100, 2), round(float(o[i] / o.max()), 2), ('low', 'mid', 'high')[int(np.argmax(k))]))
    w = SR // 2
    rms = np.array([20 * np.log10(np.sqrt((x[i:i + w] ** 2).mean()) + 1e-6) for i in range(0, max(1, len(x) - w // 2), w)])
    top = np.percentile(rms, 95)
    turns = [(round((i + 1) * .5, 1), round(float(rms[i + 1:i + 4].mean() - rms[max(0, i - 2):i + 1].mean()), 1)) for i in range(2, len(rms) - 3)]
    turns = [q for i, q in enumerate(turns) if abs(q[1]) > 4 and abs(q[1]) == max(abs(z[1]) for z in turns[max(0, i - 3):i + 4])]
    y = x if len(x) % 2 == 0 else x[:-1]
    return {'beat': b if b and b['sure'] >= 2.2 else None, 'hits': hits, 'loud': round(float(_s.loudness(y)), 1), 'balance': [round(float(v), 1) for v in _s.octaves(y)],
            'level': [round(float(v - top), 1) for v in rms], 'turns': turns}


def board(x, changes=(), first=0., layers=None, width=2000):
    """A sound to look at: its pitch over time (bright = loud), hits on top, changes in the picture as yellow lines, and below how loud it is (white; `layers` = other curves by name)."""
    from PIL import Image, ImageDraw
    from .study import _font
    H, h, left, top = 330, 130, 62, 24
    w, dur = width - left, len(x) / SR
    _, S, f = _flux(x.mean(1))
    edges = np.geomspace(35, 16000, H + 1)
    c = np.concatenate([np.zeros((len(S), 1)), np.cumsum(S ** 2, 1)], 1)
    k = np.clip(edges / f[1], 0, len(f) - 1)
    at = c[:, k.astype(int)] + (k % 1) * (c[:, np.minimum(k.astype(int) + 1, len(f))] - c[:, k.astype(int)])
    P = 10 * np.log10(np.maximum(np.diff(at, axis=1), 0) + 1e-9)
    P = P - P.max()
    i = np.linspace(0, len(P), w + 1).astype(int)
    P = np.stack([P[a:max(a + 1, b)].max(0) for a, b in zip(i, i[1:])], 1)[::-1]
    v = np.clip((P + 62) / 62, 0, 1)[..., None]
    im = Image.new('RGB', (width, top + H + h + 26), '#141418')
    im.paste(Image.fromarray((np.clip(np.concatenate([1.6 * v - .35, 1.7 * v ** 2, .9 * np.sin(np.pi * v * .8) + .3 * v ** 3], 2), 0, 1) * 255).astype(np.uint8)), (left, top))
    d, s, F = ImageDraw.Draw(im), lambda t: left + t / dur * w, _font(15)
    for q in (60, 250, 1000, 4000, 12000):
        y = top + H - np.log(q / 35) / np.log(16000 / 35) * H
        d.line((left - 6, y, left, y), fill='#999')
        d.text((6, y - 9), f'{q // 1000}k' if q >= 1000 else str(q), fill='#aaa', font=F)
    base = top + H + h + 4
    for q in range(0, int(dur) + 1, max(1, round(dur / 25))):
        d.line((s(q), base - h, s(q), base), fill='#2c2c33')
        d.text((s(q) + 3, base + 1), f'{q + first:g}', fill='#aaa', font=F)
    for t in changes:
        d.line((s(t - first), top, s(t - first), base), fill='#ffe14a')
    for t, power, _ in listen(x)['hits']:
        d.polygon([(s(t) - 5, 3), (s(t) + 5, 3), (s(t), 8 + 14 * power)], fill='#ffffff')
    n = max(1, int(.05 * SR))
    for y, colour in [*zip((layers or {}).values(), ('#5aa9ff', '#ff7ab8', '#7be08a')), (x, '#ffffff')]:
        r = [20 * np.log10(np.sqrt((y[a:a + n * 3] ** 2).mean()) + 1e-6) for a in range(0, max(1, len(y) - n), n)]
        d.line([(s(j * .05 + .075), base - np.clip((q + 54) / 54, 0, 1) * h) for j, q in enumerate(r)], fill=colour, width=2)
    X = left + 8
    for name, colour in [('level', '#fff'), *zip((layers or {}), ('#5aa9ff', '#ff7ab8', '#7be08a')), ('changes in the picture', '#ffe14a')]:
        d.text((X, base - h + 2), name, fill=colour, font=F)
        X += d.textlength(name, font=F) + 18
    return im
