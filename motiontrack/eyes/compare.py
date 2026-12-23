"""Two films next to each other: the pictures at the same share of their length, and how they differ in pace, movement, colour and sound."""
import numpy as np
from PIL import Image, ImageDraw

from .study import _font, study, tile


def _curve(d, box, r, col):
    x0, y0, x1, y1 = box
    v = np.array(r['curve']['change'][1:])
    k = max(1, len(v) // 400)
    v = np.array([q.max() for q in np.array_split(v, max(1, len(v) // k))])
    v = np.sqrt(v / 40).clip(0, 1)
    d.rectangle(box, fill='#1d1d20')
    if len(v) > 1:
        d.line([(x0 + (x1 - x0) * i / (len(v) - 1), y1 - 3 - (y1 - y0 - 6) * q) for i, q in enumerate(v)], fill=col, width=2)
    L = r['read'][1] - r['read'][0]
    for c in r['changes']:
        x = x0 + (x1 - x0) * (c['t'] - r['read'][0]) / L
        d.line((x, y0, x, y0 + 9), fill='#fff', width=2)
    for t, s, _ in (r['sound'] or {}).get('hits', []):
        x = x0 + (x1 - x0) * t / L
        d.line((x, y1 - 4 - 8 * s, x, y1), fill='#ffb340', width=2)


def compare(a, b, names=('reference', 'ours'), count=8, first=(0., 0.), last=(None, None)):
    """`a`, `b`: open Sources. Returns (text, [images], {name: study})."""
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(2) as ex:
        R = [f.result() for f in [ex.submit(study, s, first[i], last[i] if last[i] is not None else (first[i] + 180 if s.dur - first[i] > 180 else None)) for i, s in enumerate((a, b))]]
    ra, rb = R[0][0], R[1][0]
    pics, W = [], 250
    rows = 2
    for row in range(rows):
        for s, (r, T, V), n in zip((a, b), R, names):
            u = (np.arange(count) + row * count + .5) / (rows * count)
            i = np.clip((u * len(V)).astype(int), 0, len(V) - 1)
            pics.append(tile([V[k] for k in i], [f'{n} {T[i[0]]:.1f}s'] + [f'{T[k]:.1f}' for k in i[1:]], count, W, 3))
    w = max(p.width for p in pics)
    im = Image.new('RGB', (w, sum(p.height + (3 if i % 2 == 0 else 14) for i, p in enumerate(pics)) + 2 * 110 + 26), '#4a4a4e')
    y = 0
    for i, p in enumerate(pics):
        im.paste(p, (0, y))
        y += p.height + (3 if i % 2 == 0 else 14)
    d = ImageDraw.Draw(im)
    for r, n, c in ((ra, names[0], '#6cf'), (rb, names[1], '#7f7')):
        _curve(d, (0, y, w, y + 104), r, c)
        d.text((6, y + 10), f'{n}: how much moves (white ticks = changes, orange = hits in the sound)', fill='#ddd', font=_font(13))
        y += 110
    f = lambda r: {'length, s': r['read'][1] - r['read'][0], 'shots': len(r['shots']), 'usual shot, s': float(np.median([q['to'] - q['from'] for q in r['shots']])), 'shortest / longest shot, s': '{:.1f} / {:.1f}'.format(min(q['to'] - q['from'] for q in r['shots']), max(q['to'] - q['from'] for q in r['shots'])),
                   'movement': (r['movement'] or {}).get('median', 0), 'movement in busy moments': (r['movement'] or {}).get('busy', 0), 'still, %': 100 * (r['movement'] or {}).get('still', 0),
                   'usual length of a change, frames': float(np.median([c['frames'] for c in r['changes']])) * 30 / r['fps'] if r['changes'] else 0,
                   'BPM': ((r['sound'] or {}).get('beat') or {}).get('bpm', '-'), 'changes on a half beat, %*': 100 * float(np.mean([abs(c['off_beat_ms']) <= 50 for c in r['changes'] if c['off_beat_ms'] is not None] or [0])) if (r['sound'] or {}).get('beat') else '-', 'loudness, LUFS': (r['sound'] or {}).get('loud', '-')}
    fa, fb = f(ra), f(rb)
    g = lambda v: v if isinstance(v, str) else f'{v:.4g}' if abs(v) < 10 else f'{v:.0f}'
    L = [f'{"":34}{names[0]:>14}{names[1]:>14}'] + [f'{k:34}{g(fa[k]):>14}{g(fb[k]):>14}' for k in fa]
    if any((r['sound'] or {}).get('beat') for r in (ra, rb)):
        L.append('* within 50 ms; chance alone gives ' + ', '.join(f"{n} {min(1, .1 / (30 / r['sound']['beat']['bpm'])):.0%}" for n, r in zip(names, (ra, rb)) if (r['sound'] or {}).get('beat')))
    if ra['sound'] and rb['sound']:
        L.append('octaves 31 Hz-8 kHz, dB: ' + f"{names[0]} {ra['sound']['balance']}, {names[1]} {rb['sound']['balance']}")
    kinds = lambda r: ', '.join(f'{sum(c["kind"] == k for c in r["changes"])} {k}' for k in sorted({c['kind'] for c in r['changes']}, key=lambda k: -sum(c['kind'] == k for c in r['changes'])))
    L.append(f'changes: {names[0]} {kinds(ra) or "none"}; {names[1]} {kinds(rb) or "none"}')
    L.append('colours: ' + '; '.join(f"{n} " + ' '.join(f'{c} {p:.0%}' for c, p in r['colours'][:5]) for n, r in zip(names, (ra, rb))))
    return '\n'.join(L), [im], dict(zip(names, (ra, rb)))
