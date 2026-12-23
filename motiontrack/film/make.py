"""From a scene file to a finished video with sound, and a plain report of what came out.

The scene is a film of our engine (.js, see GUIDE.md) or any web page (.html with CSS, GSAP, three.js, canvas...).
Its sound comes from a file you name, from <scene>.sound.py beside it, or from the lists in the scene itself.

    python -m motiontrack.film.make ad.js ad.mp4 [--draft] [--sound music.wav] [--from 2 --to 5]
"""
import argparse
import json
import runpy
import subprocess
import sys
import tempfile
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, TimeoutError as Later
from contextlib import nullcontext
from pathlib import Path

import numpy as np

from . import check, sound as _s


_made = {}


def sound_of(scene, info, sound=None):
    """(stems or None, path of what to put under the picture or None)."""
    _s.again()
    own = Path(scene).with_suffix('.sound.py') if '://' not in str(scene) else None
    if sound:
        return {'mix': _s.load(sound)}
    if own and own.is_file():
        try:
            r = runpy.run_path(str(own))['make'](info)
        except Exception as e:                              # say where in the file of whoever wrote it
            at = [f for f in traceback.extract_tb(e.__traceback__) if Path(f.filename) == own]
            raise RuntimeError(f"{own.name}{f':{at[-1].lineno}: {at[-1].line}' if at else ''}: {type(e).__name__}: {e}") from None
        if not isinstance(r, dict):
            r = {'mix': np.asarray(r, float)}
        if 'mix' not in r:
            r['mix'] = sum(np.asarray(v, float) for v in r.values())
        m = r['mix'] = r['mix'] if r['mix'].ndim == 2 else np.stack([r['mix']] * 2, 1)
        if np.abs(m).max(initial=0) > .98:                  # louder than a file can hold: hold the peaks, change nothing else
            r['mix'] = _s.limit(m, .95)
        return r
    if info.get('sounds') or info.get('music'):
        here = Path(scene).parent
        S = [[x[0], str(here / x[1]) if '.' in x[1] else x[1], *x[2:]] for x in info.get('sounds') or []]
        key = json.dumps([info['dur'], info.get('bpm'), S, info.get('music'), [Path(x[1]).stat().st_mtime for x in S if '.' in x[1] and Path(x[1]).is_file()]])
        if key not in _made:                                # the picture changes more often than the score
            _made.clear()
            _made[key] = _s.make(info['dur'], info.get('bpm') or 120, S, info.get('music'))
        return _made[key]
    return None


def make(scene, out, draft=False, sound=None, first=0., last=None, blur=None, quality=16, **page):
    """Render. `scene`: a path, an address, or a Source that is open already. Returns (report text, facts)."""
    from motiontrack.eyes.source import FilmFile, Source
    t0 = time.time()
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    opened = isinstance(scene, Source)
    with nullcontext(scene) if opened else Source(scene, **page) as s:
        scene = s.what
        film = isinstance(s, FilmFile)
        if film:
            mine, f = s._film(.5 if draft else 1)           # a draft is drawn at half size
        info = dict(f.info if film else s.info)
        last = min(last or s.dur, s.dur)
        a, z = round(first * s.fps), round(last * s.fps)
        with ThreadPoolExecutor(1) as ex, tempfile.TemporaryDirectory() as tmp:
            job = ex.submit(sound_of, scene, info, sound)
            try:
                job.result(8)                               # a fault in the sound shows before anything is drawn
            except Later:
                pass
            silent = Path(tmp) / 'picture.mp4'
            if film:
                least = 4 if draft else max(20, info.get('samples') or 0)
                mine.submit(f.video, silent, None, least, max(least, 8 if draft else 96), a, z, 24 if draft else quality).result()
                samples = f.samples
            else:
                s.video(silent, None, 0. if draft else .5 if blur is None else blur, 12, a, z, 24 if draft else quality)
                samples = s.samples
            drawn = time.time() - t0
            stems = job.result()
            if stems:
                wav = Path(tmp) / 'mix.wav'
                m = stems['mix'][int(first * _s.SR):int(last * _s.SR)]
                _s.save(wav, m)
                subprocess.run(['ffmpeg', '-y', '-v', 'error', '-i', str(silent), '-i', str(wav), '-c:v', 'copy', '-c:a', 'aac', '-b:a', '320k', '-t', f'{(z - a) / s.fps:.4f}', '-movflags', '+faststart', str(out)], check=True)
            else:
                out.write_bytes(silent.read_bytes())
        tracks = mine.submit(f.tracks).result() if film and not draft and info.get('hero') else {}
        errors = list(dict.fromkeys(s.errors))[:6]
        size = (f.W, f.H, s.fps) if film else (s.w, s.h, s.fps)
    text, facts = report(out, info, stems, tracks, first, errors)
    if getattr(s, 'boxes', None):
        text += ''.join('\n' + x for x in standing(s.boxes, s.w, s.h))
    took = time.time() - t0
    head = f"{out}: {size[0]}x{size[1]}, {size[2]:g} fps, {(z - a) / size[2]:.2f} s, {'draft' if draft else 'final'}, made in {took:.0f} s (picture {drawn:.0f} s, {np.mean(samples):.0f} moments per frame)"
    return head + '\n' + text, {**facts, 'stems': stems, 'info': info, 'took': took, 'errors': errors}


def only_sound(scene, out, sound=None):
    """New sound for a film that is there already (or a .wav): the picture is not touched. Returns (text, stems, info)."""
    from motiontrack.eyes.source import FilmFile, Source
    t0, out = time.time(), Path(out)
    with nullcontext(scene) if isinstance(scene, Source) else Source(scene) as s:
        info = dict(s._film(.5)[1].info if isinstance(s, FilmFile) else s.info)
        stems = sound_of(s.what, info, sound)
    if not stems:
        return 'The scene has no sound.', None, info
    out.parent.mkdir(parents=True, exist_ok=True)
    said = ''
    if out.suffix == '.wav' or not out.is_file():
        out = out.with_suffix('.wav')
        _s.save(out, stems['mix'])
    else:
        with tempfile.TemporaryDirectory() as tmp:
            _s.save(Path(tmp) / 'mix.wav', stems['mix'])
            new = out.with_name(out.stem + '.new.mp4')
            subprocess.run(['ffmpeg', '-y', '-v', 'error', '-i', str(out), '-i', str(Path(tmp) / 'mix.wav'), '-map', '0:v', '-map', '1:a', '-c:v', 'copy', '-c:a', 'aac', '-b:a', '320k', '-shortest', '-movflags', '+faststart', str(new)], check=True)
            new.replace(out)
        said = ', put under the picture that was there'
    return f'{out}: sound made in {time.time() - t0:.0f} s{said}\n' + '\n'.join(heard(stems, info)), stems, info


def heard(stems, info):
    m = stems['mix']
    if len(m) <= _s.SR or np.abs(m).max() < 1e-6:
        return ['The sound is silent or very short.']
    L = [f'Sound {_s.loudness(m):.1f} LUFS, peak {20 * np.log10(np.abs(m).max() + 1e-9):.1f} dBFS, octaves 31 Hz-8 kHz {[round(float(v), 1) for v in _s.octaves(m[:len(m) // 2 * 2])]}.']
    if info.get('sounds') and 'effects' in stems and 'music' in stems:
        low = check.heard(stems['effects'], stems['music'], [x[:2] for x in info['sounds']])
        if low:
            L.append('Effects that drown in the music: ' + ', '.join(f'{k} at {t} s ({v} dB)' for t, k, v in low[:10]))
    return L


def standing(boxes, w, h):
    """Text that holds still and yet runs into other text, is cut off by the frame or is partly covered. `boxes`: moment -> what BOXES in eyes/source.py saw."""
    T, found = sorted(boxes), {}
    for a, b in zip(T, T[1:]):
        if b - a > .25:
            continue
        before = {q[0]: q for q in boxes[a]}
        now = [q for q in boxes[b] if len(q[0]) > 2 and q[5] > .6 and q[0] in before and max(abs(x - y) for x, y in zip(q[1:5], before[q[0]][1:5])) < 2]
        for i, q in enumerate(now):
            area = (q[3] - q[1]) * (q[4] - q[2])
            inside = max(0, min(q[3], w) - max(q[1], 0)) * max(0, min(q[4], h) - max(q[2], 0)) / area
            if .02 < inside < .97:
                found.setdefault(('cut off by the frame', q[0]), []).append(b)
            if inside < .5:
                continue
            if .15 < q[6] < .95:
                found.setdefault(('partly covered', q[0]), []).append(b)
            for p in now[i + 1:]:
                x = max(0, min(q[3], p[3]) - max(q[1], p[1])) * max(0, min(q[4], p[4]) - max(q[2], p[2]))
                if x > .12 * min(area, (p[3] - p[1]) * (p[4] - p[2])) and q[6] < .5 and p[6] < .5:
                    found.setdefault(('runs into other text', f'{q[0]} / {p[0]}'), []).append(b)
    L = []
    for kind in ('runs into other text', 'cut off by the frame', 'partly covered'):
        X = sorted(((k[1], v) for k, v in found.items() if k[0] == kind and len(v) > 1), key=lambda z: -len(z[1]))
        if X:
            L.append(f'Text that holds still and {kind}: ' + ', '.join(f'"{n}" {v[0]:.1f}-{v[-1]:.1f} s' for n, v in X[:8]) + (f' and {len(X) - 8} more' if len(X) > 8 else ''))
    return L


def report(out, info, stems, tracks, first=0., errors=()):
    """What can be measured on the finished file. These are findings, not verdicts: whoever made it decides."""
    from motiontrack.export.resolve import plays
    V = check.small(out)
    r = check.rhythm(V) if len(V) > 2 else {'movement': 0, 'busy': 0, 'still': 1, 'cuts': [], 'ground': '?'}
    L = [f"Movement {r['movement']:.2f} (busy moments {r['busy']:.2f}), completely still {r['still']:.0%} of the time; big changes at {' '.join(f'{c + first:g}' for c in r['cuts'][:30]) or 'none'}."]
    d = np.abs(np.diff(V.astype(np.int16), axis=0)).mean((1, 2, 3)) if len(V) > 1 else np.zeros(1)
    k, runs = 0, []
    while k < len(d):
        j = k
        while j < len(d) and d[j] < .03:
            j += 1
        if j - k >= 15:
            runs.append(f'{k / 30 + first:.1f}-{j / 30 + first:.1f}')
        k = max(j, k + 1)
    if runs:
        L.append('Nothing moves at: ' + ', '.join(runs[:12]) + ' s.')
    dark = [i / 30 + first for i in range(0, len(V), 5) if V[i].max() - V[i].min() < 6]
    if dark:
        L.append(f'Empty picture (one flat colour) at {len(dark)} of {len(range(0, len(V), 5))} moments, first at {dark[0]:.1f} s.')
    try:
        j = [q[1] for q in plays(out) if q[0] == 'snap'] if len(V) > 10 else []
        if j:
            L.append('Single-frame jumps: ' + ', '.join(f'{x + first:.2f}' for x in j[:10]) + ' (a planned cut is one of these too).')
    except Exception:
        pass
    if stems:
        L += heard(stems, info)
        if info.get('bpm') and r['cuts']:
            L.append(f"{check.on_beat([c + first for c in r['cuts']], info['bpm']):.0%} of the big changes land on a half beat ({info['bpm']} BPM).")
    else:
        L.append('No sound.')
    cut = check.outside(tracks, info.get('hero') or [], info['w'], info['h'])
    if cut:
        L.append('Cut off by the frame while holding: ' + ', '.join(f'{n} {a:.1f}-{b:.1f} s' for n, a, b in cut[:10]))
    if errors:
        L.append('Errors in the page: ' + ' | '.join(errors))
    return '\n'.join(L), r


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('scene')
    p.add_argument('out')
    p.add_argument('--draft', action='store_true')
    p.add_argument('--sound')
    p.add_argument('--from', dest='first', type=float, default=0.)
    p.add_argument('--to', dest='last', type=float)
    q = p.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    print(make(q.scene, q.out, q.draft, q.sound, q.first, q.last)[0])
