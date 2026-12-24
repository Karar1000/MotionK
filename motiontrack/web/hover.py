"""What a page does under the mouse: links, buttons and cards that react to hover, cursors that follow, buttons that lean in.

A mouse visits one element of every kind on the page, twice, with different waits. A change that starts at the same delay
after the mouse arrived in both recordings belongs to the mouse. Anything else (loops, videos, late loading) does not."""
import json
import os
from pathlib import Path

import numpy as np

from .replica import _ease
from .triggers import Take, progress, spans

PICK = r"""() => {
  const vw = innerWidth, out = [], seen = new Map();
  const live = e => { const s = getComputedStyle(e), r = e.getBoundingClientRect(); return r.width > 8 && r.height > 8 && r.left >= -2 && r.right <= vw + 2 && s.visibility !== 'hidden' && s.pointerEvents !== 'none' && (e.checkVisibility ? e.checkVisibility({ opacityProperty: true }) : true); };
  for (const e of document.querySelectorAll('a,button,[role=button],[data-mk]')) {
    const own = e.matches('a[href],button,[role=button]');
    if (!own && !(getComputedStyle(e).cursor === 'pointer' && e.parentElement && getComputedStyle(e.parentElement).cursor !== 'pointer')) continue;
    if (e.dataset.mk === undefined || !live(e) || e.parentElement.closest('a[href],button,[role=button]')) continue;
    const r = e.getBoundingClientRect(), s = getComputedStyle(e), media = !!e.querySelector('img,video,canvas,picture'), nav = !!e.closest('nav,header,[class*=header],[class*=nav]');
    const solid = !/, 0\)$|transparent/.test(s.backgroundColor) || parseFloat(s.borderTopWidth) > 0, big = r.width * r.height > 40000;
    const kind = media && big ? 'card' : big && solid ? 'panel' : solid || e.tagName === 'BUTTON' ? 'button' : nav ? 'nav' : 'link';
    const key = [kind, e.tagName, (e.className + '').split(/\s+/)[0], (e.parentElement.className + '').split(/\s+/)[0]].join('|');
    const n = seen.get(key) || 0; seen.set(key, n + 1); if (n) continue;
    out.push({ mk: +e.dataset.mk, kind, tag: e.tagName.toLowerCase(), text: (e.innerText || e.ariaLabel || '').trim().replace(/\s+/g, ' ').slice(0, 30), y: r.top + scrollY, w: r.width, h: r.height, fixed: (() => { for (let m = e; m; m = m.parentElement) if (getComputedStyle(m).position === 'fixed') return true; return false; })() });
  }
  return out.sort((a, b) => (a.fixed ? 0 : a.y) - (b.fixed ? 0 : b.y)); }"""


def targets(still, size=(1440, 900), most=12, below=5000):
    """One element of every kind that reacts to a mouse: [{mk, kind, tag, text, y, w, h}], top to bottom."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        page = b.new_page(viewport=dict(width=size[0], height=size[1]))
        page.set_content(Path(still).read_text(encoding='utf-8'), wait_until='domcontentloaded')
        page.wait_for_timeout(2500)
        got = [t for t in page.evaluate(PICK) if t['y'] < below]
        b.close()
    out, left = [], {}
    for t in got:                                                      # no more than a few of each kind, and every kind before a second of one
        left[t['kind']] = left.get(t['kind'], 0) + 1
        if left[t['kind']] <= 3:
            out.append((left[t['kind']], t))
    keep = [t for _, t in sorted(out, key=lambda q: q[0])[:most]]
    return [t for _, t in out if t in keep]


def visits(T, fps, start=3.0, stay=1.0, lean=.6, rest=1.0, height=900):
    """The mouse's route. Returns (events, [{mk, enter, lean, leave, end}] in frames)."""
    ev, log, f, at = [dict(frame=0, type='pointermove', x=2, y=2)], [], int(start * fps), 0
    n = lambda s: int(round(s * fps))
    for t in T:
        if not t['fixed'] and abs(t['y'] + t['h'] / 2 - at - height / 2) > .4 * height and t['y'] + t['h'] / 2 > height * .85:
            steps = n(.7)                                              # bring it to the middle, then let the page settle
            for k in range(steps):
                ev.append(dict(frame=f + k, type='wheel', mk=t['mk'], part=1 / (steps - k), x=2, y=height / 2))
            f, at = f + steps + n(2.4), t['y'] + t['h'] / 2 - height / 2
        v = dict(t, enter=f, lean=f + n(stay), leave=f + n(stay + lean), end=f + n(stay + lean + rest))
        ev += [dict(frame=v['enter'], type='pointermove', mk=t['mk']), dict(frame=v['lean'], type='pointermove', mk=t['mk'], at=(.78, .3)),
               dict(frame=v['leave'], type='pointermove', away=t['mk'])]
        log.append(v)
        f = v['end']
    return ev, log, f


def record(bundle, out, fps=30, most=12, below=5000, say=print, page=None, size=(1440, 900), **kw):
    """Two recordings of the saved page (or of a local `page`) with the mouse visiting. Writes visits.json next to each."""
    import importlib
    from concurrent.futures import ThreadPoolExecutor
    recorder = importlib.import_module('motiontrack.web.recorder')
    kw.setdefault('pictures', False)
    T = targets(os.path.join(bundle, 'still.html'), most=most, below=below)
    say(f'{len(T)} kinds: ' + ', '.join(f"{t['kind']} {t['text']!r}" for t in T))
    if not T:
        return []

    def one(name, start, stay, lean, rest):
        ev, log, last = visits(T, fps, start, stay, lean, rest)
        o = os.path.join(out, name)
        if page:
            recorder.record_page(page if '://' in str(page) else Path(page).resolve().as_uri(), o, fps=fps, frame_count=last + 3, viewport=size, collect_hints=False, watch=True, inputs=ev, **kw)
        else:
            recorder.replay_bundle(bundle, o, collect_hints=False, watch=True, inputs=ev, frame_total=last + 3, **kw)
        Path(o, 'visits.json').write_text(json.dumps(log), encoding='utf-8')
        return o
    with ThreadPoolExecutor(2) as pool:                                # each has its own browser and its own stopped clock
        return [f.result() for f in [pool.submit(one, 'a', 3.0, .9, .5, .9), pool.submit(one, 'b', 3.43, 1.1, .6, 1.13)]]


def _kin(names, id, target):
    """How an element stands to the one under the mouse: itself, something in it, something around it, or elsewhere."""
    if id == target:
        return 'self'
    p = id
    while p >= 0:
        p = names[p][3]
        if p == target:
            return 'inside'
    p = target
    while p >= 0:
        p = names[p][3]
        if p == id:
            return 'around'
    return 'elsewhere'


def _moves(T, V, a, z):
    """The changes that begin in frames [a, z): [(start, end)], cut at z."""
    return [(s, min(e, z)) for s, e in spans(V[a:z + 1]) for s, e in [(s + a, e + a)]]


def find_hover(bundle_a, bundle_b):
    """[{target, when: enter|lean|leave, id, kin, p, form, a, b, delay, dur, curve}] for everything that belongs to the mouse."""
    A, B = Take(bundle_a, pseudo=True), Take(bundle_b, pseudo=True)
    la, lb = (json.loads(Path(b, 'visits.json').read_text(encoding='utf-8')) for b in (bundle_a, bundle_b))
    out = []
    for va, vb in zip(la, lb):
        for when, until in (('enter', 'lean'), ('lean', 'leave'), ('leave', 'end')):
            for (id, p), (form, Va) in A.ch.items():
                if (id, p) not in B.ch or B.ch[id, p][0] != form or A.names[id][:2] != B.names[id][:2]:
                    continue
                Vb, size = B.ch[id, p][1], np.maximum(np.ptp(Va, axis=0).max(), 1e-9)
                ma, mb = _moves(A, Va, va[when], min(va[until], A.F - 1)), _moves(B, Vb, vb[when], min(vb[until], B.F - 1))
                for (a, b), (c, d) in zip(ma, mb):
                    late = (a - va[when]) * A.dt
                    if abs(late - (c - vb[when]) * B.dt) > 2.1 * A.dt or np.abs(Va[a] - Vb[c]).max() > .05 * size or np.abs(Va[b] - Vb[d]).max() > .08 * size:
                        break                                          # not the same in both: it runs on its own clock
                    q, bend = progress(Va, a, b)
                    m = dict(target=va, when=when, id=id, kin=_kin(A.names, id, va['mk']), p=p, form=form, a=Va[a], b=Va[b], delay=late, dur=(b - a) * A.dt, bend=bend, cut=b >= va[until] - 1)
                    if q is not None and bend < .03 and b - a >= 3:
                        f = _ease(A.t[a:b + 1] * 1000, q, .012, not m['cut'])
                        if f:
                            m.update(delay=f[0] / 1000 - va[when] * A.dt, dur=(f[1] - f[0]) / 1000, curve=f[2], b=Va[a] + (Va[b] - Va[a]) * f[3])
                    out.append(m)
    return A, B, out


LOOK = r"""ids => { const out = {}, find = (id, r = document) => r.querySelector(`[data-mk="${id}"]`) || [...r.querySelectorAll('*')].reduce((a, e) => a || (e.shadowRoot && find(id, e.shadowRoot)), null);
  for (const id of ids) { const e = find(id); if (!e) continue; const s = getComputedStyle(e), b = getComputedStyle(e, '::before'), a = getComputedStyle(e, '::after');
  out[id] = { w: e.offsetWidth || parseFloat(s.width) || 0, h: parseFloat(s.height) || e.offsetHeight || 0, words: (e.innerText || '').trim() ? (e.innerText || '').trim().split(/\s+/).length : 0, media: e.matches('img,video,picture,canvas'), svg: !!e.closest('svg'),
    clip: /hidden|clip/.test(getComputedStyle(e.parentElement || e).overflow), radius: s.borderTopLeftRadius, blend: s.mixBlendMode, before: parseFloat(b.width) || 0, blendBefore: b.mixBlendMode, copy: a.content.replace(/"/g, '') === (e.innerText || '').trim() || /attr/.test(a.content),
    twin: s.position === 'absolute' && !!e.textContent.trim() && !!e.parentElement && [...e.parentElement.childNodes].filter(n => n !== e).map(n => n.textContent).join('').trim() === e.textContent.trim() }; } return out; }"""


def _shape(m):
    """x, y, horizontal and vertical scale at both ends of a transform."""
    f = lambda v: (v[12], v[13], float(np.hypot(v[0], v[1])), float(np.hypot(v[4], v[5]))) if len(v) == 16 else (v[4], v[5], float(np.hypot(v[0], v[1])), float(np.hypot(v[2], v[3])))
    return f(np.asarray(m['a'], float)), f(np.asarray(m['b'], float))


def hover_rules(bundle_a, bundle_b, size=(1440, 900)):
    """What the mouse does, as rules another page can use: {'link': {...}, 'button': {...}, 'card': {...}, 'cursor': {...}}."""
    from playwright.sync_api import sync_playwright

    from .recipe import _ease_name
    A, B, M = find_hover(bundle_a, bundle_b)
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        page = b.new_page(viewport=dict(width=size[0], height=size[1]))
        page.set_content(Path(bundle_a, 'still.html').read_text(encoding='utf-8'), wait_until='domcontentloaded')
        page.wait_for_timeout(1500)
        F = {int(k): v for k, v in page.evaluate(LOOK, sorted({m['id'] for m in M})).items()}
        b.close()
    first = min((m['delay'] for m in M if m['when'] == 'enter' and m.get('curve')), default=0)     # the frame or two every reaction needs
    time = lambda m: dict(seconds=round(m['dur'], 2), ease=_ease_name(m.get('curve')) or 'ease', **({'delay': round(m['delay'] - first, 2)} if m['delay'] - first > .04 else {}))
    seen, votes = {}, {}
    for m in M:
        f, t = F.get(m['id']), m['target']
        if not f or f['svg'] or m['kin'] in ('elsewhere', 'around') or m['when'] == 'lean':
            continue
        real, got = m['p'].split('|')[-1], None
        if real == 'transform' and '|' not in m['p']:
            (x0, y0, sx0, sy0), (x1, y1, sx1, sy1) = _shape(m)
            if f['words'] and f['clip'] and f['h'] and abs(abs(y1 - y0) / f['h'] - 1) < .12 and abs(x1 - x0) < 1:
                got = 'label', dict(shift=int(round((y1 - y0) / f['h'] * 100)))
            elif not f['words'] and not f['media'] and m['kin'] == 'inside' and f['h'] and f['w'] > .7 * t['w'] and f['h'] > .7 * t['h'] and max(abs(y1 - y0) / f['h'], abs(x1 - x0) / max(f['w'], 1)) > .85:
                got = 'fill', dict(x=round((x0 - x1) / max(f['w'], 1), 2), y=round((y0 - y1) / f['h'], 2), radius=f['radius'])
                edge = next((e for e in M if e['target'] is t and e['when'] == m['when'] and e['id'] == m['id'] and e['p'] == 'border-top-left-radius' and e.get('curve')), None)
                if edge:                                               # its round edge may straighten on a clock of its own
                    got[1]['edge'] = time(edge)
            elif f['media'] and abs(sx1 - sx0) > .004:
                got = 'picture', dict(scale=[round(sx0, 3), round(sx1, 3)])
            elif m['kin'] == 'self' and max(abs(sx1 - sx0), abs(sy1 - sy0)) > .004:
                got = 'self', dict(scale=[round(sx1, 3), round(sy1, 3)] if m['when'] == 'enter' else [round(sx0, 3), round(sy0, 3)])
            elif f['twin'] and abs(sy1 - sy0) > .004:                  # a real element as the second copy, not a ::after
                got = 'copy', dict(scale=round(min(sy0, sy1), 2))
        elif real == 'scale' and '|' not in m['p'] and m['kin'] == 'self':
            v = np.ravel(m['b'] if m['when'] == 'enter' else m['a'])
            got = 'self', dict(scale=[round(float(v[0]), 3), round(float(v[min(1, len(v) - 1)]), 3)])
        elif real == 'transform' and f['copy']:
            (_, _, _, s0), (_, _, _, s1) = _shape(m)
            got = 'copy', dict(scale=round(min(s0, s1), 2))
        elif real in ('background-color', 'color', 'opacity') and '|' not in m['p'] and m['kin'] == 'self':
            got = real, dict(to=np.round(m['b'], 2).tolist())
        if got:
            kind = 'button' if any(k['target']['mk'] == t['mk'] and F.get(k['id'], {}).get('words') == 0 and k['kin'] == 'inside' and not F[k['id']]['svg'] and F[k['id']]['w'] > .7 * t['w'] for k in M) else \
                {'nav': 'link', 'panel': 'card'}.get(t['kind'], t['kind'])
            votes.setdefault((kind, got[0], m['when']), []).append(dict(got[1], **time(m)))
    for (kind, part, when), v in votes.items():
        r = sorted(v, key=lambda q: q['seconds'])[len(v) // 2]
        seen.setdefault(kind, {}).setdefault(part, {}).update({'in' if when == 'enter' else 'out': r})
    dot = _cursor(A, M, F, time)
    if dot:
        seen['cursor'] = dot
    return seen


def _stretch(A, id, skin, ms):
    """How a trailing dot is pulled long on its way: a share per pixel it still has to go, up to a most. Or None.
    `id` travels, `skin` is pulled: the same element, or one inside it."""
    left, pull, until = [], [], dict(enter='lean', lean='leave', leave='end')
    for m in ms:
        V, S, a = A.ch[id, 'transform'][1], A.ch[skin, 'transform'][1], m['target'][m['when']]
        for i, j in _moves(A, V[:, 12:14], a, min(m['target'][until[m['when']]], A.F - 1))[:1]:
            if j < min(m['target'][until[m['when']]], A.F - 1):        # it arrived, so where it was going is known
                left += np.linalg.norm(V[j, 12:14] - V[i:j, 12:14], axis=1).tolist()
                pull += ((np.linalg.norm(S[i:j, 0:3], axis=1) - np.linalg.norm(S[i:j, 4:7], axis=1)) / 2).tolist()
    left, pull = np.array(left), np.array(pull)
    if len(pull) < 6 or pull.max() < .02:
        return None
    most = float(np.max(pull))
    part = (pull > .1 * most) & (pull < .9 * most)
    if not part.any():
        return None
    per = float(np.median(pull[part] / left[part]))
    seen = left > 1                                                    # the frame the mouse jumps in is not a pull yet
    if np.median(np.abs(np.minimum(per * left, most) - pull)[seen]) > .1 * most:
        return None
    return dict(per_px=round(per, 5), most=round(most, 3))


def _cursor(A, M, F, time):
    """An element that goes wherever the mouse goes, and what it does over things that can be clicked."""
    by = {}
    for m in M:
        if m['kin'] == 'elsewhere' and m['p'] == 'transform' and np.hypot(m['b'][-4] - m['a'][-4], m['b'][-3] - m['a'][-3]) > 60:
            by.setdefault(m['id'], []).append(m)
    for id, ms in by.items():
        if len({(m['target']['mk'], m['when']) for m in ms}) < 3:
            continue
        curves, until = [], dict(enter='lean', lean='leave', leave='end')
        for m in ms:                                                   # where it is, without how it turns or stretches on the way
            V, z = A.ch[id, 'transform'][1][:, 12:14], min(m['target'][until[m['when']]], A.F - 1)
            for i, j in _moves(A, V, m['target'][m['when']], z)[:1]:
                q, bend = progress(V, i, j)
                f = q is not None and bend < .06 and j - i > 3 and _ease(A.t[i:j + 1] * 1000, q, .02, j < z)
                if f:
                    curves.append((round((f[1] - f[0]) / 1000, 2), f[2]))
        if not curves:
            continue
        d, c = sorted(curves, key=lambda q: q[0])[len(curves) // 2]
        from .recipe import _ease_name
        r, f = dict(seconds=d, ease=_ease_name(c)), F.get(id, {})
        parts = [k for k, p in A.ch if p == 'transform' and A.ch[k, p][1].shape[1] == 16 and _kin(A.names, k, id) in ('self', 'inside')]
        g = next((m for m in M if m['id'] == id and m['when'] == 'enter' and m['p'] in ('::before|transform', '::after|transform')), None)
        if g:
            (_, _, s0, _), (_, _, s1, _) = _shape(g)
            r['size'], r['over'] = [round(s * f['before'], 1) for s in (s0, s1)], time(g)
        else:                                                          # or an element of its own inside the one that travels
            grows = lambda a, b: abs(b[2] - a[2]) > .01 and max(abs(a[2] - a[3]), abs(b[2] - b[3])) < .01      # not the one that is pulled long
            g = next((m for m in M if m['when'] == 'enter' and m['p'] == 'transform' and m['id'] in parts and m['id'] != id and F.get(m['id'], {}).get('w') and grows(*_shape(m))), None)
            if g:
                r['size'], r['over'] = [round(q[2] * F[g['id']]['w'], 1) for q in _shape(g)], time(g)
        pull = next(filter(None, (_stretch(A, id, k, ms) for k in parts)), None)
        if pull:
            r['stretch'] = pull
        blend = [f.get('blend'), f.get('blendBefore')]
        r['invert'] = any(q in ('difference', 'exclusion') for q in blend)
        return r
    return None


def hover_rows(H, P):
    """Rules + the new page's links and buttons -> rows for the player's table."""
    T, L = [], lambda ks: ', '.join(ks)
    if 'link' in H and P.get('links'):
        T.append({'name': 'links', 'what': L(P['links']), 'on': 'hover', **H['link']})
    if 'button' in H and P.get('buttons'):
        T.append({'name': 'buttons', 'what': L(P['buttons']), 'on': 'hover', **H['button']})
    if 'card' in H and P.get('pictures'):
        T.append({'name': 'pictures', 'what': L(P['pictures']), 'on': 'hover', **H['card']})
    if 'cursor' in H:
        T.append({'name': 'cursor', 'on': 'pointer', **H['cursor']})
    return T
