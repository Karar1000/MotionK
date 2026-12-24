"""A website's motion as a recipe that fits other pages: rules per kind of element, not values per element.

`triggers.find` says what starts each move. Here the moves are grouped (all words of one sentence are one rule), sizes
become relative where that is what the site did (120 % of a word's own height, not 47 px), and the delay between
neighbours becomes either a fixed step or a fixed total, whichever holds for all groups of different length."""
import json
from pathlib import Path

import numpy as np

FACTS = r"""(ids) => { const find = (id, r = document) => r.querySelector(`[data-mk="${id}"]`) || [...r.querySelectorAll('*')].reduce((a, e) => a || (e.shadowRoot && find(id, e.shadowRoot)), null);      // also in a shadow DOM
  const out = {}, exact = (a, b) => Math.abs(parseFloat(a) - b) < 1 ? parseFloat(a) : b;      // offset sizes are whole px
  for (const id of ids) { const e = find(id); if (!e) continue;
    const s = getComputedStyle(e), r = e.getBoundingClientRect(), up = []; let clip = false, n = e.parentElement;
    for (let k = 0; n && k < 12; k++, n = n.parentElement) { if (n.dataset.mk) up.push(+n.dataset.mk); if (k < 2 && /hidden|clip/.test(getComputedStyle(n).overflow)) clip = true; }
    const t = (e.innerText || '').trim();
    out[id] = { tag: e.tagName.toLowerCase(), font: parseFloat(s.fontSize), clip, up, w: exact(s.width, e.offsetWidth) || r.width, h: exact(s.height, e.offsetHeight) || r.height, words: t ? t.split(/\s+/).length : 0,
      media: !!(e.matches('img,video,picture,canvas') || e.querySelector('img,video,canvas')), nav: !!e.closest('nav,header,[class*=header],[class*=nav]'), fixed: (() => { for (let m = e; m; m = m.parentElement) if (/fixed|sticky/.test(getComputedStyle(m).position)) return true; return false; })() }; }
  return out; }"""


def facts(still, ids, size=(1440, 900)):
    """What the moving elements are (size, font, whether a parent clips them), read from the still copy."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        page = b.new_page(viewport=dict(width=size[0], height=size[1]))
        page.set_content(Path(still).read_text(encoding='utf-8'), wait_until='domcontentloaded')
        page.wait_for_timeout(2500)
        out = page.evaluate(FACTS, sorted({int(i) for i in ids}))
        b.close()
    return {int(k): v for k, v in out.items()}


def _parts(m, box):
    """A move's start and end in CSS words, with lengths in px and as a share of the element's own size."""
    p, a, b = m['p'], np.asarray(m['a'], float), np.asarray(m['b'], float)
    out = {}
    if p == 'transform':
        if len(a) == 16:
            a, b = a[[0, 1, 4, 5, 12, 13]], b[[0, 1, 4, 5, 12, 13]]
        for name, i, ref in (('x', 4, box['w']), ('y', 5, box['h'])):
            if abs(a[i] - b[i]) > .5:
                out[name] = dict(px=(a[i], b[i]), own=(a[i] / ref, b[i] / ref) if ref else None)
        sa, sb = np.hypot(a[0], a[1]), np.hypot(b[0], b[1])
        if abs(sa - sb) > 2e-3:
            out['scale'] = dict(v=(sa, sb))
        elif abs(sa - 1) > 2e-3:
            out['scale'] = dict(v=(sa, sa))
        ha, hb = np.hypot(a[2], a[3]), np.hypot(b[2], b[3])
        if abs(ha - hb) > 2e-3 and abs((ha - hb) - (sa - sb)) > 2e-3:
            out['scaleY'] = dict(v=(ha, hb))
        ra, rb = np.degrees(np.arctan2(a[1], a[0])), np.degrees(np.arctan2(b[1], b[0]))
        if abs(ra - rb) > .2 and min(sa, sb) > .01:
            out['rotate'] = dict(v=(ra, rb))
    elif p == 'opacity':
        out['opacity'] = dict(v=(a[0], min(1, max(0, b[0]))))
    elif m['form'].startswith('inset('):
        out['clip'] = dict(v=(a.tolist(), b.tolist()), form=m['form'])
    elif p == 'clip-path':
        out['shape'] = dict(v=(a.tolist(), b.tolist()), form=m['form'])
    return out


def _ease_name(c):
    return c if c is None or isinstance(c, str) else 'cubic-bezier(' + ', '.join(f'{v:.2f}' for v in c) + ')'


def rules(A, moves, F):
    """Moves -> rules. Each rule: what it applies to, its trigger, from/to, duration, curve, delay and stagger."""
    byel = {}
    for m in moves:
        if m['id'] in F and m['trigger'] != '?' and (m.get('curve') or m['trigger'] == 'scroll'):
            for k, v in _parts(m, F[m['id']]).items():
                byel.setdefault((m['id'], m['trigger'], round(m['start'], 1) if m['trigger'] != 'scroll' else 0), []).append((k, v, m))
    items = []
    for (id, trig, _), ps in byel.items():
        m = ps[0][2]
        items.append(dict(id=id, trigger=trig, f=F[id], start=min(p[2]['start'] for p in ps), y=m['y'], delay=m['delay'], lag=m['lag'],
                          parts={k: dict(v, dur=n['dur'], ease=_ease_name(n.get('curve')), late=n['start']) for k, v, n in ps}))
    groups = []
    for it in sorted(items, key=lambda i: (i['start'], i['id'])):
        for g in groups:
            o = g[-1]
            shared = next((u for u in it['f']['up'] if u in o['f']['up']), None)
            near = shared is not None and it['f']['up'].index(shared) <= 3 and o['f']['up'].index(shared) <= 3
            same = it['trigger'] == o['trigger'] and it['f']['tag'] == o['f']['tag'] and set(it['parts']) == set(o['parts']) and \
                abs(it['f']['font'] - o['f']['font']) < .5 and all(abs(it['parts'][k]['dur'] - o['parts'][k]['dur']) < .12 for k in it['parts'])
            if near and same and it['trigger'] != 'scroll' and it['start'] - o['start'] < .8:
                g.append(it)
                break
        else:
            groups.append([it])
    out = []
    for g in groups:
        g.sort(key=lambda i: i['start'])
        o, st = g[0], np.array([i['start'] for i in g])
        each = float(np.polyfit(np.arange(len(g)), st, 1)[0]) if len(g) > 1 else 0.0
        r = dict(n=len(g), ids=[i['id'] for i in g], trigger=o['trigger'], tag=o['f']['tag'], font=o['f']['font'], clip=o['f']['clip'], nav=o['f']['nav'], fixed=o['f']['fixed'],
                 media=o['f']['media'], words=o['f']['words'], w=o['f']['w'], h=o['f']['h'], screen=A.size, each=each, total=each * (len(g) - 1), delay=float(st[0] if o['trigger'] == 'load' else max(0, (o['delay'] or 0) - 2 * A.dt)),      # a page needs two frames to notice that something came into view
                 y=o['y'], lag=o['lag'], text=' '.join(A.names[i['id']][2] for i in g)[:50], move={})
        for k in o['parts']:
            ps = [i['parts'][k] for i in g]
            c = dict(dur=round(float(np.median([p['dur'] for p in ps])), 3), ease=max({p['ease'] for p in ps} - {None} or {None}, key=[p['ease'] for p in ps].count))
            if 'px' in ps[0]:
                c['px'], c['own'] = np.median([p['px'] for p in ps], 0).round(2).tolist(), np.median([p['own'] for p in ps], 0).round(4).tolist()
            else:
                c['v'], c['form'] = ps[0]['v'], ps[0].get('form')
            r['move'][k] = c
        if r['trigger'] == 'view':                                     # where on the screen the element was when it set off
            box, i = A.box(o['id'], int(round(o['start'] / A.dt)))
            if box:
                off = r['move']['y']['px'][0] if 'y' in r['move'] else 0        # it may start out moved away from its place
                r['at'] = round((box[1] + A.y[i] - r['y'] - off) / A.size[1], 3)
        if r['trigger'] == 'scroll' and 'y' in r['move']:
            r['cross'] = _crossing(A, o, r)
        out.append(r)
    return out


def _crossing(A, o, r):
    """A scroll-driven shift, as a share of the element's height from entering the screen below to leaving it above."""
    box, i = A.box(o['f']['up'][0], 0) if o['f']['up'] else (None, None)
    if not box or r['y'][1] - r['y'][0] < 100:
        return None
    # the slope between the ends: where it stops, the last step is cut short
    m = o['parts']['y']
    V = A.ch[o['id'], 'transform'][1]
    v, y, (lo, hi) = V[:, 13 if V.shape[1] == 16 else 5], A.y, sorted(m['px'])
    k = (v > lo + 1e-3) & (v < hi - 1e-3)
    if len(np.unique(y[k])) < 3:
        return None
    rate, zero = np.polyfit(y[k], v[k], 1)
    top, h, vh = box[1] + A.y[i], box[3], A.size[1]
    return [round(float(zero + rate * at) / h * 100, 1) for at in (top - vh, top + h)]


def settle(R):
    """Decide what the site's author meant: own-size or px, fixed step or fixed total. Rules that agree are evidence."""
    for k in ('x', 'y'):
        fam = {}
        for r in R:
            if k in r['move'] and r['trigger'] != 'scroll':
                m = r['move'][k]
                fam.setdefault((m['ease'], round(m['dur'], 1)), []).append(r)
        for g in fam.values():
            px, own = (np.array([max(np.abs(r['move'][k][u])) for r in g]) for u in ('px', 'own'))
            hs = {round(r['h']) for r in g}
            rel = np.ptp(own) / own.mean() < np.ptp(px) / px.mean() if len(hs) > 1 else abs(own[0] * 20 - round(own[0] * 20)) < .06
            for r in g:
                r['move'][k]['unit'] = '%' if rel else 'px'
    fam = {}
    for r in R:
        if r['n'] > 1:
            fam.setdefault((r['tag'], r['clip'], tuple(sorted(r['move']))), []).append(r)
    for g in fam.values():
        big = [r for r in g if r['n'] > 3]
        tot, each = np.array([r['total'] for r in big or g]), np.array([r['each'] for r in big or g])
        fixed = len({r['n'] for r in big}) > 1 and np.ptp(tot) / tot.mean() < np.ptp(each) / each.mean()
        for r in g:
            r['stagger'] = dict(total=round(r['total'], 3)) if fixed else dict(each=round(r['each'], 3))
    return R


def tell(r):
    """One rule in one line."""
    f = lambda m, k: (f"{k} {m['own'][0] * 100:.0f}% -> {m['own'][1] * 100:.0f}% of its own size" if m.get('unit') == '%' else f"{k} {m['px'][0]:.0f} -> {m['px'][1]:.0f} px") if 'px' in m else f"{k} {np.round(m['v'][0], 2)} -> {np.round(m['v'][1], 2)}"
    return f"{r['trigger']:6} {r['n']:3}x {r['tag']:5} {r['text'][:26]!r:29} " + '; '.join(f"{f(m, k)}, {m['dur']:.2f}s {m['ease']}" for k, m in r['move'].items()) + \
        (f" | stagger {r['stagger']}" if 'stagger' in r else '') + f" | delay {r['delay']:.2f}" + (f" | at {r['at']}" if 'at' in r else '') + (' | clipped' if r['clip'] else '') + (f" | trail {r['lag']}" if r['trigger'] == 'scroll' else '')
