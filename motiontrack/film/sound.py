"""Music and sound effects for a film, made from nothing: every note is computed, so there is nothing to license.

The film says when things happen (FILM.sounds) and how the music goes (FILM.music); picture and sound share one clock.
`balance` = level per octave of a reference (31 Hz to 8 kHz); the mix is bent towards it, never by more than 6 dB.
"""
import wave
from functools import lru_cache

import numpy as np
from scipy.signal import butter, fftconvolve, sosfilt, sosfiltfilt

SR = 48000
RNG = np.random.default_rng(7)
_START = RNG.bit_generator.state
OCT = [31.5, 63, 125, 250, 500, 1000, 2000, 4000, 8000]


def again():
    """Chance starts over: the same score sounds the same every time."""
    RNG.bit_generator.state = _START


def T(d):
    return np.arange(int(d * SR)) / SR


def hz(m):
    return 440 * 2 ** ((m - 69) / 12)


def filt(x, kind, f, order=2):
    return sosfilt(butter(order, f, kind, fs=SR, output='sos'), x, axis=0)


def noise(d):
    return RNG.standard_normal(int(d * SR))


def env(d, a=.003, r=None, shape=5.):
    t = T(d)
    return np.minimum(1, t / a) * np.exp(-shape * t / (r or d)) * np.minimum(1, (d - t) / .004)


def pan(x, p=0.):
    a = (p + 1) * np.pi / 4
    return np.stack([x * np.cos(a), x * np.sin(a)], 1) * 1.414


def width(x, ms=11):
    d = int(ms * SR / 1000)
    return np.stack([x, np.concatenate([np.zeros(d), x[:-d]]) if len(x) > d else x], 1)


def both(*parts):
    """Sounds of different lengths on top of each other."""
    out = np.zeros((max(len(p) for p in parts), 2))
    for p in parts:
        out[:len(p)] += p if p.ndim == 2 else p[:, None]
    return out


class Track:
    def __init__(self, dur):
        self.x = np.zeros((int(dur * SR), 2))

    def add(self, t, y, g=1.):
        if y.ndim == 1:
            y = np.stack([y, y], 1)
        a = int(round(t * SR))
        if a < 0:
            y, a = y[-a:], 0
        y = y[:max(0, len(self.x) - a)]
        self.x[a:a + len(y)] += y * g


def room(d=1.6, dark=5200, pre=.012):
    n = np.stack([noise(d), noise(d)], 1) * np.exp(-6.2 * T(d) / d)[:, None]
    n = filt(filt(n, 'low', dark), 'high', 220)
    n = np.concatenate([np.zeros((int(pre * SR), 2)), n])
    return n / np.sqrt((n ** 2).sum(0)).mean()


def wet(x, ir, g):
    return np.stack([fftconvolve(x[:, c], ir[:, c])[:len(x)] for c in (0, 1)], 1) * g


# -------------------------------------------------------------------- instruments
@lru_cache(64)
def _saw(n):
    """One turn of a saw made of its first n overtones, read off below instead of adding up every sine for every sample."""
    k = np.arange(1, n + 1)
    c = np.zeros(8193, complex)
    c[k] = -.5j / k * 16384
    y = np.fft.irfft(c, 16384)
    return np.append(y, y[0])


def saws(m, d, voices=7, spread=.14, bright=36):
    """A stack of slightly detuned saws, without the harsh mirror tones (built from its overtones)."""
    t = T(d)
    out = np.zeros((len(t), 2))
    for v in range(voices):
        k = (v / (voices - 1) - .5) * 2 if voices > 1 else 0
        f = hz(m + k * spread)
        x = (f * t + RNG.random()) % 1 * 16384
        i = x.astype(np.int64)
        w = _saw(max(1, min(bright, int(15000 / f))))
        y = w[i] + (w[i + 1] - w[i]) * (x - i)
        out += pan(y, k * .8)
    return out / voices


def stab(chord, d=.42, cut=(3600, 500), tau=.09):
    y = sum(saws(m, d) for m in chord) / len(chord) ** .7
    lo, hi = filt(y, 'low', cut[1]), filt(y, 'low', cut[0])
    e = np.exp(-T(d) / tau)[:, None]
    return (hi * e + lo * (1 - e)) * env(d, .002, d, 3.2)[:, None]


def pad(chord, d):
    t = T(d)
    y = sum(saws(m, d, 5, .1, 14) for m in chord) / len(chord) ** .7
    return filt(y, 'low', 1500) * (np.minimum(1, t / .5) * np.minimum(1, (d - t) / .5))[:, None]


def bass(m, d):
    t = T(d)
    f = hz(m)
    y = np.sin(2 * np.pi * f * t) + .5 * np.tanh(2.2 * np.sin(2 * np.pi * f * 2 * t)) * np.exp(-t / .22) + .3 * np.sin(2 * np.pi * f * 4 * t) * np.exp(-t / .16)
    return y * np.minimum(1, t / .004) * np.minimum(1, (d - t) / .02)


def bell(m, d=.9, idx=1.7, ratio=3.0, tau=.24):
    t = T(d)
    f = hz(m)
    return np.sin(2 * np.pi * f * t + idx * np.exp(-t / (tau * .35)) * np.sin(2 * np.pi * f * ratio * t)) * np.exp(-t / tau) * np.minimum(1, t / .002)


def kick():
    t = T(.34)
    return np.tanh(1.5 * np.sin(2 * np.pi * (46 * t + (150 - 46) * .024 * (1 - np.exp(-t / .024)))) * np.exp(-t / .13)) + .22 * filt(noise(.34), 'high', 2500) * np.exp(-t / .004)


def clap():
    d = .3
    y = np.zeros(int(d * SR))
    for k, a in enumerate((0, .011, .021)):
        n = noise(d - a) * np.exp(-T(d - a) / (.008 if k < 2 else .07))
        y[int(a * SR):int(a * SR) + len(n)] += n[:len(y) - int(a * SR)]
    return width(filt(filt(y, 'high', 900), 'low', 7500), 7)


def hat(open_=False):
    d = .22 if open_ else .06
    return filt(noise(d), 'high', 7600, 4) * np.exp(-T(d) / (.07 if open_ else .014))


# -------------------------------------------------------------------- effects
def sweep(d, f0, f1, peak=.6, q=.42, p0=-.6, p1=.6, shape=2.2):
    """Air moving past: noise whose colour slides from f0 to f1, loudest at `peak` of its length."""
    t = T(d) / d
    c = np.geomspace(120, 12000, 16)
    at = np.log(f0) + (np.log(f1) - np.log(f0)) * t
    y = sum(filt(noise(d), 'band', [f / 1.22, min(f * 1.22, 23000)]) * np.exp(-((np.log(f) - at) / q) ** 2 / 2) for f in c)
    e = np.where(t < peak, (t / peak) ** shape, np.clip((1 - t) / (1 - peak), 0, 1) ** (shape * .8))
    a = (p0 + (p1 - p0) * t + 1) * np.pi / 4
    y = y * e
    y = np.stack([y * np.cos(a), y * np.sin(a)], 1)
    return y / np.abs(y).max()


def blip(f0, f1, d=.07, tau=.02):
    t = T(d)
    return np.sin(2 * np.pi * (f0 * t + (f1 - f0) * t * t / (2 * d))) * np.exp(-t / tau) * np.minimum(1, t / .001)


def thud(d=.5, f=58):
    t = T(d)
    return np.sin(2 * np.pi * (f * t + 90 * .02 * (1 - np.exp(-t / .02)))) * np.exp(-t / .12) + .5 * filt(noise(d), 'low', 900) * np.exp(-t / .03)


def effect(kind, i, key):
    """One sound: (samples, level, seconds before the moment). `i` counts earlier uses, so repeats climb the scale."""
    sc = [key + 12 * (k // 7) + (0, 2, 4, 5, 7, 9, 11)[k % 7] for k in range(28)]
    side = -1 if i % 2 else 1
    if kind == 'pop':
        return both(pan(blip(520 + 60 * (i % 4), 980 + 90 * (i % 4), .08, .018), .15 * side), pan(.3 * bell(sc[14 + (i * 2) % 7], .3, .6, 2, .06), -.2 * side)), .30, 0
    if kind == 'click':
        y = np.zeros(int(.12 * SR))
        for a, g in ((0, 1), (.062, .6)):
            n = filt(noise(.02), 'band', [1800, 7000]) * np.exp(-T(.02) / .0022) + .5 * blip(1900, 1500, .02, .003)
            y[int(a * SR):int(a * SR) + len(n)] += g * n
        return y, .95, 0
    if kind == 'whoosh':
        return sweep(.62, 420, 3400, .55, p0=-.7 * side, p1=.7 * side), .58, .34
    if kind == 'bigwhoosh':
        return sweep(1.0, 240, 5200, .6, .5, -.9 * side, .9 * side), .72, .55
    if kind == 'swing':
        return sweep(.5, 700, 260, .35, p0=.9 * side, p1=.2 * side), .56, .12
    if kind == 'slide':
        return np.concatenate([sweep(.34, 900, 2800, .5, p0=.5, p1=-.5)]) * .8, .42, .02
    if kind == 'lift':
        return sweep(.6, 300, 1800, .6, p0=0, p1=.2), .5, .1
    if kind == 'suck':
        return sweep(.5, 300, 6500, .94, .5, -.3, .3, 3.2), .66, .2
    if kind == 'fly':
        t = T(.75)
        y = sweep(.75, 900, 4200, .6, .35, -.6 * side, .6 * side) * .9
        t = t[:len(y)]
        w = np.sin(2 * np.pi * np.cumsum(700 + 900 * np.sin(np.pi * t / .75)) / SR) * np.sin(np.pi * t / .75) ** 2
        return y + pan(.12 * w), .52, 0
    if kind == 'flip':
        y = np.zeros((int(.5 * SR), 2))
        for k in range(5):
            s = sweep(.16, 1200, 3200, .5, p0=(-1) ** k * .7, p1=(-1) ** k * .2) * (1 - k * .14)
            a = int(k * .07 * SR)
            y[a:a + len(s)] += s[:len(y) - a]
        return y, .6, 0
    if kind == 'tick':
        return both(pan(bell(sc[7 + min(i % 22, 14)], .1, .5, 2, .022), .3 * side), pan(.4 * blip(3000, 2600, .02, .003))), .24, 0
    if kind == 'thud':
        return thud(), .8, 0
    if kind == 'ripple':
        y = np.zeros((int(1.3 * SR), 2))
        for k, n in enumerate((14, 16, 18, 21)):
            b = pan(bell(sc[n], .9, 1.1, 3, .2), (-1) ** k * .5) * (.8 ** k)
            a = int(k * .1 * SR)
            y[a:a + len(b)] += b[:len(y) - a]
        return y, .24, 0
    if kind == 'success':
        y = np.zeros((int(1.8 * SR), 2))
        for a, n in ((0, 14), (.0, 18), (.125, 21), (.125, 16)):
            b = pan(bell(sc[n], 1.5, 1.5, 3, .38), .3 * (n % 3 - 1))
            y[int(a * SR):int(a * SR) + len(b)] += b[:len(y) - int(a * SR)]
        return y, .32, 0
    if kind == 'boom':
        t = T(1.8)
        y = pan(np.sin(2 * np.pi * (38 * t + 60 * .09 * (1 - np.exp(-t / .09)))) * np.exp(-t / .42))
        c = np.stack([noise(1.8), noise(1.8)], 1) * np.exp(-t / .3)[:, None]
        return y + .35 * filt(filt(c, 'high', 1500), 'low', 11000), .85, 0
    if kind == 'land':
        n = (14, 16, 18)[i % 3]
        return both(pan(bell(sc[n], 1.1, 1.6, 3, .3), .2 * side), pan(.8 * thud(.3, 70))), .42, 0
    if kind == 'logo':
        y = np.zeros((int(3.4 * SR), 2))
        for k, n in enumerate((14, 16, 18, 21, 23, 25)):
            b = pan(bell(sc[n], 2.6, 1.3, 3, .6), (-1) ** k * .6)
            a = int(k * .055 * SR)
            y[a:a + len(b)] += b[:len(y) - a]
        return y, .3, 0
    raise ValueError(f'no built-in sound {kind!r}. Built in: pop click whoosh bigwhoosh swing slide lift suck fly flip tick thud ripple success boom land logo. For any other sound give a file path, or make it yourself in <film>.sound.py')


# -------------------------------------------------------------------- the score
def make(dur, bpm=120, sounds=(), music=None, balance=None, loud=-14., kinds=None, bed=None):
    """Returns {'music', 'effects', 'mix'}: arrays of n x 2.

    sounds: [time, kind] or [time, kind, level]. A kind is one of ours, a name in `kinds` ({name: samples, or f(i) that
    returns samples}), or the path of a sound file. `bed` is your own music (n x 2) in place of the built-in score; no music and no bed = effects only.
    """
    if music is None:
        music = {'chords': [[62, 65, 69]], 'parts': [[0, 'none']]}
    b = 60 / bpm
    key = music.get('key', 62)
    prog = music['chords']
    parts = music['parts'] + [[dur, 'stop']]
    part = lambda t: [p for a, p in parts if a <= t + 1e-6][-1]
    drums, low, keys, air = (Track(dur) for _ in range(4))
    K, C, Hc, Ho = kick(), clap(), hat(), hat(True)
    duck = np.ones(int(dur * SR))
    dip = 1 - .62 * np.exp(-T(.32) / .085)
    cache = {}

    def hit(t, g=1.):
        drums.add(t, K, .72 * g)
        a = int(t * SR)
        n = min(len(dip), len(duck) - a)
        duck[a:a + n] = np.minimum(duck[a:a + n], 1 - (1 - dip[:n]) * g)

    chord_at = lambda t: prog[int(t / (4 * b)) % len(prog)]
    body = lambda c: [c[0] - 12, c[2] - 12] + list(c)             # root and fifth an octave down: the warmth
    ARP = [0, 2, 1, 3, 2, 1, 3, 2]
    for s in range(int(dur / (b / 4))):
        t = s * b / 4
        p = part(t)
        c = chord_at(t)
        q, bar = s % 4, s % 16
        if p in ('intro', 'groove', 'full') and q == 0:
            hit(t, .8 if p == 'intro' else 1)
        if p in ('groove', 'full') and bar in (4, 12):
            drums.add(t, C, .30)
        if p in ('intro', 'groove', 'full') and q == 2:
            drums.add(t, pan(Ho, .2), .06 if p == 'intro' else .12)
        if p == 'full' and q != 2:
            drums.add(t, pan(Hc, -.3 if q % 2 else .3), (.10, .05, 0, .06)[q])
        if p in ('groove', 'full', 'intro') and bar in (0, 3, 6, 8, 11, 14):
            k = (tuple(c), p == 'intro')
            if k not in cache:
                cache[k] = stab(body(c), cut=(1900, 520) if p == 'intro' else (4200, 620))
            keys.add(t, cache[k], .62 if p == 'intro' else .42)
        if p in ('groove', 'full') and bar in (0, 3, 6, 8, 11, 14):
            low.add(t, bass(c[0] - 24 if c[0] - 24 >= 26 else c[0] - 12, b * (.7 if bar % 8 else .72)), .34)
        if p in ('full', 'air', 'intro') and s % 2 == 0:
            m = c[ARP[(s // 2) % 8] % len(c)] + 12 + (12 if (s // 2) % 8 in (3, 6) else 0)
            air.add(t, pan(bell(m, .7, 1.2, 2, .15), .5 * (-1) ** (s // 2)), .085 if p == 'full' else .11)
    for i, (a, p) in enumerate(parts[:-1]):
        z = parts[i + 1][0]
        if p in ('air', 'rise', 'thin', 'groove'):
            t = a
            while t < z - 1e-6:
                e = min(z, (int(t / (4 * b) + 1e-6) + 1) * 4 * b)
                keys.add(t, pad(body(chord_at(t)), e - t + .5 if e < z else e - t), {'groove': .1, 'air': .42}.get(p, .5))
                t = e
        if p == 'rise':                                         # a climb: faster and faster drums and brighter air
            d = z - a
            air.add(a, sweep(d, 300, 7000, .97, .6, -.2, .2, 1.8), .22)
            t = a
            while t < z - .06:
                u = (t - a) / d
                drums.add(t, C, .10 + .16 * u * u)
                t += b / (1 if u < .34 else 2 if u < .67 else 4)
            low.add(a, bass(chord_at(a)[0] - 12, d) * np.linspace(.6, 1, int(d * SR)), .3)
        if p == 'full':
            n = np.stack([noise(2.2), noise(2.2)], 1) * np.exp(-T(2.2) / .5)[:, None]
            drums.add(a, filt(n, 'high', 5000), .16)
        if p == 'hits':
            for k in range(3):
                hit(a + k * b)
                c = prog[k % len(prog)]
                keys.add(a + k * b, stab(body(c), .46), .5)
                low.add(a + k * b, bass(c[0] - 12, b * .85), .34)
            air.add(a + 3 * b, sweep(z - a - 3 * b, 250, 8000, .96, .6, 0, 0, 2.4), .3)
        if p == 'end':
            hit(a)
            c = prog[music.get('home', 0)]
            y = stab(body(c) + [c[0] + 12, c[1] + 12], 3.4, (5200, 900), .6)
            keys.add(a, y, .5)
            keys.add(a, pad(c, dur - a) * np.linspace(1, .0, int((dur - a) * SR))[:, None], .3)
            low.add(a, bass(c[0] - 12, 2.4) * np.exp(-T(2.4) / .8), .42)
            n = np.stack([noise(3), noise(3)], 1) * np.exp(-T(3) / .7)[:, None]
            drums.add(a, filt(n, 'high', 4500), .2)
    small, big = room(.7, 7000), room(2.4, 6000)
    d = duck[:, None]
    m = drums.x + wet(drums.x - filt(drums.x, 'low', 300), small, .10) + low.x * d + (keys.x + wet(keys.x, big, .16) + air.x + wet(air.x, big, .3)) * (.25 + .75 * d)
    fx, seen = Track(dur), {}
    for t, kind, *more in sounds:
        if kinds and kind in kinds:
            y = kinds[kind](seen.get(kind, 0)) if callable(kinds[kind]) else kinds[kind]
            g, before = .7, 0
        elif '.' in kind:
            y, g, before = load(kind), .7, 0
        else:
            y, g, before = effect(kind, seen.get(kind, 0), key)
        g *= more[0] if more else 1
        seen[kind] = seen.get(kind, 0) + 1
        fx.add(t - before, y, g)
    e = fx.x + wet(fx.x, big, .16)
    if bed is not None:
        m = np.zeros_like(m)
        k = min(len(m), len(bed))
        m[:k] = np.asarray(bed, float)[:k].reshape(k, -1) @ (np.eye(2) if np.ndim(bed) == 2 else np.ones((1, 2)))
    m, e = m * .62, e * .8
    if np.abs(m).max(initial=0) < 1e-9 and np.abs(e).max(initial=0) < 1e-9:
        return {'music': m, 'effects': e, 'mix': m + e}
    if balance is not None:
        m = towards(m, m + e, balance)
    mix = m + e
    g = 10 ** ((loud - loudness(mix)) / 20)
    fade = np.ones(len(mix))
    n = int(.5 * SR)
    fade[-n:] = np.linspace(1, 0, n) ** 1.5
    out = limit(mix * g * fade[:, None])
    k = np.abs(out).max(1) / np.maximum(1e-9, np.abs(mix * g * fade[:, None]).max(1))
    k = np.where(np.abs(mix).max(1) > 1e-6, k, 1)[:, None]        # the stems keep the limiter, so that together they are the mix
    return {'music': m * g * fade[:, None] * k, 'effects': e * g * fade[:, None] * k, 'mix': out}


def octaves(x):
    """Mean level per octave in dB, relative to the loudest octave."""
    y = x.mean(1)
    n = 8192
    w = np.hanning(n)
    P = np.mean([np.abs(np.fft.rfft(y[i:i + n] * w)) ** 2 for i in range(0, len(y) - n, n // 2)], 0)
    f = np.fft.rfftfreq(n, 1 / SR)
    v = np.array([10 * np.log10(P[(f >= c / 2 ** .5) & (f < c * 2 ** .5)].sum() + 1e-12) for c in OCT])
    return v - v.max()


def towards(m, whole, balance, most=6.):
    want = np.array(balance, float)
    want -= want.max()
    d = want - octaves(whole)
    d = np.clip(d - np.median(d), -most, most)
    n = 4096
    f = np.fft.rfftfreq(n, 1 / SR)
    g = np.interp(np.log2(np.maximum(f, 20)), np.log2(OCT), d)
    h = np.fft.fftshift(np.fft.irfft(10 ** (g / 20), n)) * np.hanning(n)
    return np.stack([fftconvolve(m[:, c], h, 'same') for c in (0, 1)], 1)


def loudness(x):
    """Loudness as broadcast measures it (BS.1770, with its gates), in LUFS."""
    y = filt(x, 'high', 38, 2)
    hi = filt(x, 'high', 1500, 1)
    y = y + .58 * filt(hi, 'high', 38, 2)
    n, h = int(.4 * SR), int(.1 * SR)
    p = np.array([(y[i:i + n] ** 2).mean(0).sum() for i in range(0, len(y) - n, h)])
    L = -.691 + 10 * np.log10(p + 1e-12)
    p = p[L > -70]
    L = L[L > -70]
    keep = L > -.691 + 10 * np.log10(p.mean()) - 10
    return -.691 + 10 * np.log10(p[keep].mean())


def limit(x, top=.85, look=.004):
    """Keep every peak under `top` without clicks: the gain goes down a little before the peak arrives."""
    a = np.abs(x).max(1)
    g = np.minimum(1, top / np.maximum(a, 1e-9))
    n = int(look * SR)
    from scipy.ndimage import minimum_filter1d, uniform_filter1d
    g = uniform_filter1d(minimum_filter1d(g, 2 * n + 1), n)
    r = np.exp(-1 / (.08 * SR))
    if g.min() < 1:                                             # let go slowly
        q = 1.
        idx = np.flatnonzero(minimum_filter1d(g, SR // 2) < 1)
        for i in idx:
            q = min(g[i], 1 - (1 - q) * r)
            g[i] = q
    return np.clip(x * g[:, None], -top, top)


def load(path):
    """Any sound file as n x 2 at 48 kHz."""
    import subprocess
    p = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-vn', '-f', 'f32le', '-ac', '2', '-ar', str(SR), '-'], capture_output=True)
    if p.returncode:
        raise ValueError(f'cannot read the sound {path}: {p.stderr.decode(errors="replace")[:200]}')
    return np.frombuffer(p.stdout, np.float32).reshape(-1, 2).astype(float)


def save(path, x):
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(2)
        w.setsampwidth(3)
        w.setframerate(SR)
        i = np.clip(np.round(x * (2 ** 23 - 1) + RNG.random(x.shape) - .5), -2 ** 23, 2 ** 23 - 1).astype('<i4')
        w.writeframes(i.reshape(-1, 1).view(np.uint8).reshape(-1, 4)[:, :3].tobytes())
