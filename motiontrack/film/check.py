"""Checks for a finished film. Each one stands for a fault that was seen once with the eye."""
import subprocess

import numpy as np

from . import sound as _s


def small(path, fps=30, w=192, h=108):
    raw = subprocess.run(['ffmpeg', '-loglevel', 'error', '-i', str(path), '-vf', f'fps={fps},scale={w}:{h}:flags=area', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, h, w, 3)


def rhythm(frames, fps=30):
    """How much a film moves, measured the same way for a reference and for ours."""
    d = np.abs(np.diff(frames.astype(np.int16), axis=0)).mean((1, 2, 3))
    peaks = [i for i in range(1, len(d) - 1) if d[i] > 8 and d[i] == d[max(0, i - 8):i + 9].max()]
    edge = np.median(np.concatenate([frames[:, :4].reshape(-1, 3), frames[:, -4:].reshape(-1, 3)]), 0)
    return {'seconds': len(frames) / fps, 'movement': float(np.median(d)), 'busy': float(np.percentile(d, 90)), 'still': float((d < .03).mean()),
            'cuts': [round((i + 1) / fps, 2) for i in peaks], 'ground': '#%02x%02x%02x' % tuple(int(v) for v in edge)}


def heard(effects, music, sounds, least=-12.):
    """Effects that drown in the music: (time, kind, dB against the music) in the band where the effect lives."""
    out = []
    for t, kind in sounds:
        a = max(0, int((t - .03) * _s.SR))
        e, m = (x[a:a + int(.16 * _s.SR)].mean(1) for x in (effects, music))
        if len(e) < 1000:
            continue
        E, M = (np.abs(np.fft.rfft(v * np.hanning(len(v)))) ** 2 for v in (e, m))
        b = np.array_split(np.arange(3, len(E) * 2 // 3), 40)
        r = max(10 * np.log10((E[k].sum() + 1e-9) / (M[k].sum() + 1e-9)) for k in b if E[k].sum() >= .05 * E.max())
        if r < least:
            out.append((t, kind, round(float(r), 1)))
    return out


def on_beat(cuts, bpm, off=.05):
    """Share of the cuts that fall on a half beat."""
    b = 30 / bpm
    return float(np.mean([abs(c / b - round(c / b)) * b <= off for c in cuts])) if cuts else 1.


def outside(tracks, names, w=1920, h=1080, edge=24, hold=.35):
    """Main layers that are cut off by the frame while they hold: (name, from, to). Passing through on the way in or out is fine."""
    out = []
    for n in names:
        run = None
        rows = sorted(tracks.get(n, []))
        by = {}
        for t, x0, y0, x1, y1, o in rows:
            if o > .5:
                by.setdefault(round(t, 3), []).append(x0 < edge or y0 < edge or x1 > w - edge or y1 > h - edge)
        for t in sorted(by):
            if any(by[t]):
                run = run or [t, t]
                run[1] = t
            else:
                if run and run[1] - run[0] >= hold:
                    out.append((n, *run))
                run = None
        if run and run[1] - run[0] >= hold:
            out.append((n, *run))
    return out
