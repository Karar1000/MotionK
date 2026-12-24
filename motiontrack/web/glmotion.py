"""Motion inside a WebGL canvas. `glwatch.js` writes down every command the page gave the graphics card; here the frames
that give the same commands become one list, and the numbers that change between them become curves, like the curves
of any other element. player.js gives the commands again, with those curves and without the page's scripts."""
import asyncio
import base64
import json
import os
import re
from pathlib import Path
from urllib.parse import urljoin

import numpy as np

from . import drawmotion

FLOAT = re.compile(r'uniform(\d|Matrix\d(x\d)?)fv?$|vertexAttrib\df|clearColor$|blendColor$')
SCREEN = re.compile(r'draw(Arrays|Elements|Range)|clear$')
HERE = os.path.dirname(os.path.abspath(__file__))
FINE = 2e-5                 # a curve may be off by this share of the value's own range: small dots show small errors
number = lambda a: isinstance(a, (int, float)) and not isinstance(a, bool)


def _shape(op):
    """The command without its numbers and data: frames with equal shapes give the same commands."""
    name, back, on, args = op
    f = lambda a: '#' if number(a) else ('v', a.get('t'), len(a['v'])) if isinstance(a, dict) and 'v' in a else next(iter(a)) if isinstance(a, dict) and ('b' in a or 'u' in a or 'bm' in a) else json.dumps(a)
    return name, back, on, tuple(f(a) for a in (args or []))


def _segments(frames, shape=_shape):
    out = []
    for i, ops in enumerate(frames):
        k = tuple(map(shape, ops))
        if out and out[-1][2] == k:
            out[-1][1] += 1
        else:
            out.append([i, 1, k])
    return [(a, n) for a, n, _ in out]


def _draws(frames):
    """Which frames put something on the screen (and not only into a texture)."""
    out, fb = [], None
    for ops in frames:
        hit = False
        for name, _, _, a in ops:
            if name == 'bindFramebuffer' and a[0] in (0x8D40, 0x8CA9):
                fb = a[1]
            hit |= fb is None and bool(SCREEN.match(name))
        out.append(hit)
    return out


def _keeps(c, frames):
    """Whether a frame may build on what an earlier one left behind (trails, fluids): then no frame may be given twice.
    2: only because it draws into hidden pictures, which a glow does as well. `settle` finds out."""
    if (c['attrs'] or {}).get('preserveDrawingBuffer') or any(op[0] == 'beginTransformFeedback' for ops in frames[1:] for op in ops):
        return 1
    return 2 * any(op[0] == 'bindFramebuffer' and op[3][1] is not None or op[0].startswith('copyTex') for ops in frames[1:] for op in ops)


async def _steady(page, ids, seconds, gpu=None):
    from playwright.async_api import async_playwright

    from .recorder import _CHROMIUM_ARGS, _GPU_ARGS, use_gpu
    async with async_playwright() as p:
        b = await p.chromium.launch(headless=True, args=[a for a in _CHROMIUM_ARGS if 'begin-frame' not in a and 'deterministic' not in a] + (_GPU_ARGS if use_gpu(gpu) else []))
        try:
            tab, out = await b.new_page(), {}
            await tab.add_init_script('window.__motionk = {}; window.__motionkStages = null')      # the player waits for us
            await tab.add_init_script(path=os.path.join(HERE, 'steady.js'))
            await tab.route(re.compile(r'^https?:'), lambda r: r.abort())
            await tab.goto(Path(page).resolve().as_uri(), wait_until='domcontentloaded')
            await tab.evaluate('() => window.__motionkReady')
            for i in ids:
                out[i] = await asyncio.wait_for(tab.evaluate('([i, ms]) => window.__motionkSteady(i, ms)', [i, 1000 * seconds / len(ids)]), 2 * seconds)
            return out
        finally:
            await b.close()


def settle(page, M, seconds=60, gpu=None):
    """Find the frames of a recording in which a scene with hidden pictures does not build on its last frame, so that the
    player may draw it at any moment. What is not proven in time stays as it is: held at the recorded frames."""
    ask = {c['id']: c for c in M.get('gl', {}).get('canvases', []) if c.get('keeps') == 2}
    if not ask:
        return
    try:
        got = asyncio.run(_steady(page, list(ask), seconds, gpu))
    except Exception:                                    # smoothness is not worth losing the copy
        return
    for i, free in got.items():
        if any(free):
            ask[i].update(keeps=0, free=free)
            for s in ask[i]['segs']:
                s['keeps'] = int(not all(free[s['at']:s['at'] + max(1, s['n'] - 1)]))      # the last one may be held for what follows; to jump back that does not matter


def _moving(op):
    """(numbers that may follow a curve, their place among the arguments) of a command, or None."""
    name, _, _, a = op
    if FLOAT.match(name) and a:
        lead = 1 if name.startswith(('uniform', 'vertexAttrib')) else 0
        if all(number(x) for x in a[lead:]) and len(a) > lead:
            return a[lead:], lead
        if isinstance(a[-1], dict) and 'v' in a[-1] and a[-1]['v']:
            return a[-1]['v'], len(a) - 1
    return None


def fit_canvas(c, total, dt):
    """One canvas as the player reads it. In a command's arguments, {c: n} is curve n and {k: [...]} one value per frame."""
    from .replica import fit_channel
    frames = [[] for _ in range(total - len(c['frames']))] + c['frames']
    rest, segs, ch = frames[1:], [], []
    # Follow each value through the whole recording, also where the page starts or stops drawing something else:
    # the n-th time a frame sets it is taken to be the same thing in every frame.
    series, place = {}, []
    for i, ops in enumerate(rest):
        count, here = {}, []
        for op in ops:
            m = _moving(op)
            if m:
                who = op[3][0] if isinstance(op[3][0], dict) else {}
                k = (json.dumps(who), op[0], len(m[0]))
                count[k] = count.get(k, 0) + 1
                what = c['names'].get(str(who.get('o')), op[0]).replace('[0]', '')
                here.append(((*k, count[k]), what))
                series.setdefault(here[-1][0], {})[i] = m[0]
            else:
                here.append(None)
        place.append(here)
    curve, made, named = {}, {}, {}
    for k, at in series.items():
        now, V = at[min(at)], []
        for i in range(len(rest)):
            now = at.get(i, now)
            V.append(now)
        if all(v == V[0] for v in V) or not np.isfinite(V).all():      # a page may give a value that is no number, and see something for it: that is no curve
            continue
        what = next(h[1] for h in place[min(at)] if h and h[0] == k)
        same = (what, json.dumps(V))
        if same not in made:
            named[what] = named.get(what, 0) + 1
            made[same] = len(ch)
            text = [', '.join(f'{x:.9g}'.replace('e+', 'e') for x in v) for v in V]
            f = fit_channel('gl|--' + what + (f' {named[what]}' if named[what] > 1 else ''), text, dt, FINE)
            for s in f['s']:
                s[0], s[1] = s[0] + dt, s[1] + dt               # the first frame belongs to the setup
            ch.append(dict(f, id=c['id']))
        curve[k] = made[same]
    for a, n in _segments(rest):
        part = rest[a:a + n]
        ops = [list(op) for op in part[0]]
        for j, op in enumerate(ops):
            args, rows, h = op[3] or [], [f[j][3] or [] for f in part], place[a][j]
            at = _moving(op)[1] if h else 0
            if h and h[0] in curve and all(r[:at] == args[:at] for r in rows):
                op[3] = args[:at] + [dict(c=curve[h[0]])]
            else:                                              # counts, sizes, whole buffers: exactly as they were
                op[3] = [x if all(r[i] == x for r in rows) else dict(k=[r[i] for r in rows]) for i, x in enumerate(args)]
        segs.append(dict(at=a + 1, n=n, ops=ops))
    points = max([op[3][2] for f in frames for op in f if op[0] == 'drawArrays' and op[3][0] == 0] or [0])
    return dict(id=c['id'], kind=c['kind'], attrs=c['attrs'], size=c['size'], setup=frames[0], segs=segs, ch=ch,
                drawn=[int(v) for v in _draws(frames)], points=points, keeps=_keeps(c, frames), note=c.get('note'))


def _embed(bundle, G):
    """The pictures a WebGL canvas uses, as they came over the network. From another place (a file on disk, say) a page
    may not use them as textures by address."""
    want = {G['urls'][i].split('#')[0]: i for i in G.get('tex', []) if G['urls'][i].startswith('http')}
    har = Path(bundle, 'capture.har')
    if not want or not har.is_file():
        return
    got, moved = {}, {}
    for e in json.loads(har.read_text(encoding='utf-8'))['log']['entries']:
        u, r = e['request']['url'].split('#')[0], e['response']
        if r['status'] == 200 and (r.get('content') or {}).get('text'):
            got[u] = r['content']
        elif 300 <= r['status'] < 400 and r.get('redirectURL'):
            moved[u] = urljoin(u, r['redirectURL']).split('#')[0]
    for u, i in want.items():
        for _ in range(20):                          # the page knows the first address, the file came from the last
            u = u if u in got else moved.get(u, u)
        if u in got:
            c = got[u]
            text = c['text'] if c.get('encoding') == 'base64' else base64.b64encode(c['text'].encode()).decode()
            G['urls'][i] = f"data:{(c.get('mimeType') or 'image/png').split(';')[0]};base64,{text}"
    left = [i for i in want.values() if G['urls'][i].startswith('http')]
    for c in G['canvases'] if left else []:
        story = json.dumps(c['frames'])
        if any(f'{{"u": {i}}}' in story for i in left) or any(b[0].get('u') in left and f'{{"bm": {n}}}' in story for n, b in enumerate(G.get('bitmaps', []))):
            c['note'] = c.get('note') or 'a picture in it is not in our copy, only its address: it can be missing when the copy is opened from disk'


def held(c):
    """How many frames of this canvas the player shows as they were recorded, with no movement in between."""
    if 'free' in c:
        return c['free'][1:].count(0)
    return len(c['drawn']) if c.get('keeps') else sum(s['n'] for s in c['segs'] if s.get('keeps'))


def fit(bundle, total, dt):
    """(what the player needs or None, canvases that could not be copied: [id, why])."""
    path = Path(bundle, 'gl.json')
    if not path.is_file():
        return None, []
    G = json.loads(path.read_text(encoding='utf-8'))
    _embed(bundle, G)
    flat = sum(c['kind'] == '2d' and not c['gave'] for c in G['canvases'])
    good = [drawmotion.fit_canvas(c, total, dt, max(8, 80 // flat)) if c['kind'] == '2d' else fit_canvas(c, total, dt) for c in G['canvases'] if not c['gave']]
    return (dict(blobs=G['blobs'], urls=G.get('urls', []), tex=G.get('tex', []), bitmaps=G.get('bitmaps', []), canvases=good) if good else None), [[c['id'], c['gave']] for c in G['canvases'] if c['gave']]
