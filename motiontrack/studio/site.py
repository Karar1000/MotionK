"""A website in Studio: recorded, rebuilt without its own scripts, and compared (motiontrack.web.replica)."""
import io
import json
import math
import os
import re
import shutil
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np

HIDE = ('will-change', 'pointer-events', 'transform-origin', 'perspective-origin')


def _num(v):
    return f'{round(v, 2) + 0.0:g}'                    # + 0.0: never '-0'


def _parts(n):
    """matrix numbers -> what a person would call them."""
    a, b, c, d, x, y, z = (*n, 0) if len(n) == 6 else (n[0], n[1], n[4], n[5], n[12], n[13], n[14])
    sx = math.hypot(a, b)
    return dict(x=x, y=y, z=z, **{'scale x': sx, 'scale y': (a * d - b * c) / sx if sx > 1e-6 else math.hypot(c, d),
                                  'turn': math.degrees(math.atan2(b, a))})


def change(p, form, a, b):
    """'y 20 → 0 px' for a move from a to b, or '' when nothing visible changes."""
    if p.startswith('gl|'):                              # a value of a canvas's own drawing program
        parts = form.split(', ')
        if '(' in form or re.search('[a-z%]', form.replace('\0', '', 1)) and len(parts) != len(a):          # a colour, a font
            fill = lambda v: re.sub('\0', lambda m, it=iter(v): _num(next(it)), form)
            return f'{p[5:]} {fill(a)} → {fill(b)}' if fill(a) != fill(b) else ''
        if any(q != '\0' for q in parts):                                                                   # x 10, y 20
            d = [f"{q[:-1]}{_num(x)} → {_num(y)}" for q, x, y in zip(parts, a, b) if abs(x - y) > 1e-3]
            return f"{p[5:]}: {', '.join(d)}" if d else ''
        d = [(x, y) for x, y in zip(a, b) if abs(x - y) > 1e-3]
        return f"{p[5:]} {', '.join(f'{_num(x)} → {_num(y)}' for x, y in d[:4])}" if d else ''
    p = p.split('|')[-1]
    if p == 'transform' and len(a) in (6, 16):
        A, B = _parts(a), _parts(b)
        if abs(A['scale x'] - A['scale y']) < .01 and abs(B['scale x'] - B['scale y']) < .01:
            A['scale'], B['scale'] = A.pop('scale x'), B.pop('scale x')
            del A['scale y'], B['scale y']
        unit = dict(x=(' px', .5), y=(' px', .5), z=(' px', .5), turn=('°', .2))
        return ', '.join(f'{k} {_num(A[k])} → {_num(B[k])}{unit.get(k, ("",))[0]}' for k in A
                         if abs(A[k] - B[k]) > unit.get(k, ('', .004))[1])
    if max(abs(x - y) for x, y in zip(a, b)) < 1e-3:
        return ''
    fill = lambda v: re.sub('\0', lambda m, it=iter(v): _num(next(it)), form)
    return f'{p} {fill(a)} → {fill(b)}'


def moves(M):
    """Every single move: a stretch of one property on one element. ease is None where the motion could only be
    copied point by point."""
    out = []
    for c in M['ch'] + [c for g in M.get('gl', {}).get('canvases', []) for c in g['ch']]:
        if c['kind'] == 'steps' or c['p'] in HIDE or c['p'][0] == '#':
            continue
        run = []
        for t0, t1, a, b, e in c['s']:
            if t1 <= t0:
                continue
            if e is None and run and run[-1]['ease'] is None and abs(run[-1]['t1'] - t0) < 1:
                run[-1].update(t1=t1, b=b)
            else:
                run.append(dict(id=c['id'], p=c['p'], t0=t0, t1=t1, ease=e, a=a, b=b))
        for m in run:
            what = change(c['p'], c['f'], m.pop('a'), m.pop('b'))
            if what or m['t1'] - m['t0'] > 3 * M['dt']:
                out.append(dict(m, t0=round(m['t0']), t1=round(m['t1']), what=what or f"{c['p'].split('|--')[-1]} there and back"))
    return sorted(out, key=lambda m: (m['t0'], m['id']))


def name(names, id):
    tag, cls, text, up = names[id]
    if 0 < len(text) <= 28 and '{' not in text:
        return text
    return cls or (f'{tag} in {name(names, up)}' if up >= 0 and tag != 'body' else tag)


def groups(mv, names, dt):
    """Moves that belong together: the same change on several elements, one after the other (a stagger)."""
    got = []
    for m in mv:
        ease = m['ease'] if isinstance(m['ease'], str) else m['ease'] and 'curve'
        inside = m['p'].startswith('gl|')                # many things in one canvas: they share its id
        key = (re.sub(r' \d+$', '', m['p']) if inside else m['p'], ease, re.sub(r'-?\d[\d.e-]*', '', re.sub(r'^([a-z ]+?) \d+:', r'\1:', m['what']) if inside else m['what']))
        ms = m['t1'] - m['t0']
        g = next((g for g in got if g['key'] == key and abs(g['ms'] - ms) < (1.5 * dt if ease else 6 * dt)
                  and m['t0'] - g['starts'][-1] < 700 and (inside or m['id'] not in g['ids'])), None)
        if g:
            g['ids'].append(m['id'])
            g['starts'].append(m['t0'])
        else:
            got.append(dict(key=key, ids=[m['id']], starts=[m['t0']], ms=ms, ease=m['ease'], what=m['what']))
    out = []
    for g in got:
        d, ids = np.diff(g['starts']), list(dict.fromkeys(g['ids']))
        if len(ids) < len(g['ids']):                      # many things in the same canvas
            g['what'] = f"{len(g['ids'])} alike, the first: {g['what']}"
        out.append(dict(ids=ids, names=[name(names, i) for i in ids[:4]], n=len(ids), at=g['starts'][0], last=g['starts'][-1], ms=g['ms'],
                        ease=g['ease'], every=int(np.median(d)) if len(d) else 0, what=g['what']))
    return out


def travelled(M):
    """How far the page went, px. Many sites leave the real scroll at 0 and slide the whole page instead."""
    y = [[v[5 if len(v) == 6 else 13] for s in c['s'] for v in (s[2], s[3])] for c in M['ch']
         if c['p'] == 'transform' and c['kind'] != 'steps' and len(c['s'][0][2]) in (6, 16)]
    return max([max(M['scroll']) - min(M['scroll'])] + [max(v) - min(v) for v in y])


def make_take(folder, r, size, asked):
    M = json.load(open(os.path.join(folder, 'motion.json'), encoding='utf-8'))
    W = json.load(open(os.path.join(folder, 'original', 'watch.json'), encoding='utf-8'))
    mv = moves(M)
    ids = {m['id'] for m in mv}
    boxes = {i: [] for i in ids}
    for f, fr in enumerate(W['frames']):
        for i, b in fr['box'].items():
            if int(i) in ids:
                boxes[int(i)].append([f, *(round(v) for v in b)])
    return dict(kind='web', url=r['url'], fps=r['fps'], frames=list(range(r['frames'])), W=size[0], H=size[1], off=r['off'],
                off_median=r['off_median'], off_worst=r['off_worst'], worst_frame=r['worst_frame'], checked=r['checked'],
                wrong=r.get('wrong'), scroll=M['scroll'], asked_scroll=asked, travelled=round(travelled(M)), moves=mv, groups=groups(mv, M['names'], M['dt']),
                names={i: name(M['names'], i) for i in ids}, boxes=boxes, clean=sum(m['ease'] is not None for m in mv),
                canvas=[dict(id=c['id'], points=c['points'], note=c.get('note'), off_median=c['off_median'], off_worst=c['off_worst']) for c in r.get('canvas', [])],
                uncopied=[f'{why} (it fills up to {part}% of the picture)' for _, part, why in r['missing']] if 'missing' in r else [why for _, why in r.get('uncopied', [])],
                entered=r.get('entered'), waits=r.get('waits'),
                astray=[dict(name=name(M['names'], i), px=px, frame=f) for i, px, f in r['astray'][:6]])


def _shrink(folder):
    """Once compared, the lossless frames and the network recording are only weight (over 100 MB a take)."""
    def one(job):
        cv2.imwrite(job[1], cv2.imread(job[0]), [cv2.IMWRITE_JPEG_QUALITY, 92])
    jobs = []
    for which in ('original', 'ours'):
        src = os.path.join(folder, which, 'frames')
        jobs += [(os.path.join(src, f), os.path.join(folder, which, f'{int(f[:-4])}.jpg')) for f in os.listdir(src) if f.endswith('.png')]
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(one, jobs))
    for which in ('original', 'ours'):
        shutil.rmtree(os.path.join(folder, which, 'frames'))
        for f in ('capture.har', 'watch.json', 'gl.json'):
            if os.path.isfile(os.path.join(folder, which, f)):
                os.remove(os.path.join(folder, which, f))
    shutil.rmtree(os.path.join(folder, 'probe'), ignore_errors=True)


def scored(take):
    """A score says nothing when nearly all of the picture is video or canvas, which is not compared."""
    return take['checked'] >= 25


def wrong(take):
    """(the largest part of the page that looks wrong at once, %, its frame, in how many frames), or None for an older take."""
    v = [share for share, _ in take.get('wrong') or []]
    return (max(v), v.index(max(v)), sum(x > 0 for x in v)) if v else None


def verdict(take):
    """What the agent gets back: small, and it says what deserves a second look."""
    look, ok, bad = [], scored(take), wrong(take)
    look += [f'a canvas is missing in our copy: {why}' for why in take.get('uncopied', [])]
    if take.get('waits'):
        look.append(f"the site waits behind a button '{take['waits']}' that was not pressed, so this is only what comes before it: ask the person, then record again with enter")
    if take.get('entered'):
        look.append(f"pressed '{take['entered']['text']}' to get in, at {take['entered']['frame'] / take['fps']:.1f} s")
    if not ok:
        look.append('almost nothing could be compared, so there is no score: judge it by eye')
    if ok and take['off_worst'] > 1:
        look.append(f"frame {take['worst_frame']} is {take['off_worst']}% off: look at it")
    if ok and bad and bad[0] >= 1:
        look.append(f'at frame {bad[1]} something looks wrong on {bad[0]}% of the page, in {bad[2]} frames in all: look at it')
    look += [f"{a['name']} is in the wrong place at frame {a['frame']}" for a in take['astray'][:3] if ok and take['off_worst'] > 1]
    if take['travelled'] < .3 * take['asked_scroll']:
        look.append('the page hardly scrolled, so its intro was probably still running: raise start')
    if take['checked'] < 95:
        look.append(f"{100 - take['checked']:.0f}% of the picture is video or canvas and was not compared")
    look += [f"a canvas is up to {c['off_worst']}% off: look at it" for c in take.get('canvas', []) if (c['off_worst'] or 0) > 5]
    look += [f"a canvas: {c['note']}" for c in take.get('canvas', []) if c.get('note')]
    return dict(take=take.get('take'), kind='web', moving=len(take['names']), groups=len(take['groups']),
                off_percent=take['off_median'] if ok else None, worst_percent=take['off_worst'] if ok else None, worst_frame=take['worst_frame'] if ok else None,
                **(dict(wrong_percent=bad[0], wrong_frame=bad[1], wrong_frames=bad[2]) if ok and bad else {}),
                clean=f"{take['clean']}/{len(take['moves'])} moves have a clean curve", check=look or ['nothing stands out'])


def run(s, seconds=None, scroll=None, start=None, enter=None):
    """Record the session's site, rebuild its motion and add the result."""
    from ..web.replica import recreate
    src = s.meta['source']
    src.update({k: v for k, v in dict(seconds=seconds, scroll=scroll, start=start, enter=enter).items() if v is not None})
    s.meta['frames'] = list(range(int(src['seconds'] * src['fps'])))
    s.save()
    folder = f'site/{time.strftime("%H%M%S")}-{os.getpid()}'
    size = (s.meta['W'], s.meta['H'])
    r = recreate(src['url'], os.path.join(s.dir, folder), src['seconds'], src['scroll'], src['fps'], size, src['start'], enter=src.get('enter') or 'auto',
                 say=lambda text, frac: s.add('motionk', 'progress', text=text, frac=frac))
    take = dict(make_take(os.path.join(s.dir, folder), r, size, src['scroll']), folder=folder)
    _shrink(os.path.join(s.dir, folder))
    take['take'] = s.add_take(take)
    s.add('motionk', 'result', **verdict(take))
    return take


def picture(s, frame, take, width=1500):
    """Original, ours, and where they differ (red), next to each other."""
    a, b = s.site_image(take, 'original', frame), s.site_image(take, 'ours', frame)
    d = (b * .3 + 170).astype(np.uint8)
    d[cv2.absdiff(a, b).max(2) > 24] = (0, 0, 255)
    k = width / 3 / a.shape[1]
    return np.hstack([cv2.resize(x, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) for x in (a, b, d)])


def packed(s, take):
    """What a person saves: our version and its motion as one .zip."""
    out = io.BytesIO()
    with tempfile.TemporaryDirectory() as d, zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        export(s, take, d)
        for f in sorted(os.listdir(d)):
            z.write(os.path.join(d, f), f)
    return out.getvalue()


def export(s, take, path, dots=False):
    """index.html: the page without its scripts, playing our motion. motion.json: the motion as data."""
    os.makedirs(path, exist_ok=True)
    src = os.path.join(s.dir, take['folder'])
    with open(os.path.join(src, 'page.html'), encoding='utf-8') as f, open(os.path.join(path, 'index.html'), 'w', encoding='utf-8') as g:
        g.write(f.read())
    keep = {k: take[k] for k in ('url', 'fps', 'off_median', 'off_worst', 'scroll', 'groups', 'names', 'moves')}
    with open(os.path.join(path, 'motion.json'), 'w', encoding='utf-8') as g:
        json.dump(keep, g, ensure_ascii=False, indent=1)
    if not dots:
        return []
    from ..web import dots as cloud
    D = cloud.read(os.path.join(path, 'index.html'))
    cloud.write(D, os.path.join(path, 'dots.usdc' if cloud.can_usdc() else 'dots.usda'))
    return cloud.summary(D)
