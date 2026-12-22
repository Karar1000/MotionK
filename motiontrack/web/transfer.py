"""Put one website's motion on another page.

The rules from `recipe` are matched to the new page by the part an element plays (navigation, headline, main picture,
running text further down, ...), not by its name or size. The result is one plain script: a table a person can edit,
and a short player without any library."""
import json
import os
from pathlib import Path

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))

ROLES = r"""() => {
  const vh = innerHeight, vw = innerWidth, all = [...document.body.querySelectorAll('*')], top = e => e.getBoundingClientRect().top + scrollY;
  const name = e => { if (e === document.body) return 'body'; const q = [], t = e.tagName.toLowerCase(), one = s => document.querySelectorAll(s).length === 1;
    if (one(t)) return t; for (const c of e.classList) if (one('.' + c)) return '.' + c; if (e.id) return '#' + e.id;
    const up = name(e.parentElement), kin = [...e.parentElement.children].filter(c => c.tagName === e.tagName); return `${up} > ${t}` + (kin.length > 1 ? '' : ''); };
  const text = e => [...e.childNodes].some(n => n.nodeType === 3 && n.data.trim()), font = e => parseFloat(getComputedStyle(e).fontSize), words = e => e.innerText.trim().split(/\s+/).length;
  const head = document.querySelector('header'), out = { header: head && name(head), nav: [], title: null, lead: [], main: null, pictures: [], labels: [], texts: [], blocks: [] };
  const inHead = e => head && head.contains(e), links = head ? [...head.querySelectorAll('a,button')] : [];
  out.nav = [...new Set(links.map(name))];
  const heads = all.filter(e => text(e) && !inHead(e)), early = heads.filter(e => top(e) < vh), t = early.sort((a, b) => font(b) - font(a))[0]; out.title = t && name(t);
  const pics = all.filter(e => /^(IMG|VIDEO|PICTURE|CANVAS)$/.test(e.tagName) && e.getBoundingClientRect().width > vw * .25);
  const hold = e => { const p = e.parentElement; return p.children.length === 1 ? p : e; }, m = pics.sort((a, b) => top(a) - top(b))[0]; out.main = m && name(hold(m));
  out.pictures = [...new Set(pics.filter(e => /hidden|clip/.test(getComputedStyle(e.parentElement).overflow)).map(name))];
  const said = [t];
  for (const e of heads) { if (e === t || inHead(e)) continue; const k = top(e) < vh ? 'lead' : /^H[2-6]$/.test(e.tagName) ? 'labels' : font(e) >= 24 && words(e) > 2 ? 'texts' : null; if (k) { out[k].push(name(e)); said.push(e); } }
  // whole blocks below the first screen that hold nothing which already moves by itself
  const quiet = e => top(e) >= vh && !said.some(s => e.contains(s) || s.contains(e)) && (!m || !(e.contains(m) || m.contains(e))) && e.getBoundingClientRect().height > vh * .2;
  for (const e of all) if (quiet(e) && !quiet(e.parentElement)) out.blocks.push(name(e));
  // what a mouse can click: solid buttons and plain links
  const solid = e => { const s = getComputedStyle(e); return !/, 0\)$|transparent/.test(s.backgroundColor) || parseFloat(s.borderTopWidth) > 0; };
  const click = all.filter(e => e.matches('a[href],button,[role=button]') && !e.querySelector('img,video,canvas') && e.innerText.trim());
  out.buttons = click.filter(solid).map(name); out.links = click.filter(e => !solid(e)).map(name).map(n => out.buttons.length ? `${n}:not(${out.buttons.join(',')})` : n);
  // what follows the main picture, and the page's own strongest section colour with the text colour used on it
  const box = m && hold(m), next = []; for (let e = box && box.nextElementSibling; e; e = e.nextElementSibling) next.push(name(e)); out.next = next;
  const rgb = c => (c.match(/[\d.]+/g) || []).map(Number), chroma = c => c[3] === 0 ? -1 : Math.max(...c.slice(0, 3)) - Math.min(...c.slice(0, 3));
  const strong = all.filter(e => e.getBoundingClientRect().width > vw * .9).map(e => [chroma(rgb(getComputedStyle(e).backgroundColor)), e]).sort((a, b) => b[0] - a[0])[0];
  out.accent = strong && strong[0] > 24 ? [getComputedStyle(strong[1]).backgroundColor, getComputedStyle(strong[1]).color] : null;
  for (const k in out) if (Array.isArray(out[k]) && k !== 'accent') out[k] = [...new Set(out[k])];
  return out; }"""


def roles(page_path, size=(1440, 900)):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        page = b.new_page(viewport=dict(width=size[0], height=size[1]))
        page.goto(Path(page_path).resolve().as_uri())
        page.wait_for_timeout(500)
        out = page.evaluate(ROLES)
        b.close()
    return out


def _side(r, k):
    """The CSS of one end of a move (k = 0: start, 1: end)."""
    out = {}
    for p, m in r['move'].items():
        if p in 'xy':
            out[p] = (f"{m['own'][k] * 100:.0f}%" if m['unit'] == '%' else f"{m['px'][k]:.0f}px").replace('-0', '0')
        elif p in ('opacity', 'scale'):
            out[p] = abs(round(float(m['v'][k]), 2))
        elif p == 'clip':
            out['inset'] = ' '.join(f'{round(v) or 0}%' for v in m['v'][k][:4])
    return out


def _parts(r):
    """Properties that share timing and curve move together."""
    fam = {}
    for p, m in r['move'].items():
        fam.setdefault((m['dur'], m['ease']), []).append(p)
    names, a, b = dict(clip='inset'), _side(r, 0), _side(r, 1)
    pick = lambda d, ps: {names.get(p, p): d[names.get(p, p)] for p in ps}
    return {('and'.join(ps)): {'from': pick(a, ps), 'to': pick(b, ps), 'seconds': round(d, 2), 'ease': e} for (d, e), ps in fam.items()}


def plan(R, P, stages=(), zones=()):
    """Rules + roles of the new page -> the table the player reads, and what each row came from."""
    says = lambda r: r['tag'] == 'span' and (r['clip'] and 'y' in r['move'] or 'clip' in r['move']) and (r['n'] > 1 or r['words'] == 1)
    big = lambda rs: max(rs, key=lambda r: r['font'], default=None)
    load, view = [r for r in R if r['trigger'] == 'load'], [r for r in R if r['trigger'] == 'view']
    lw, vw = [r for r in load if says(r)], [r for r in view if says(r)]
    title, text = big(lw), big(vw)
    lead = big([r for r in lw if r is not title]) or title
    label = min(vw, key=lambda r: r['font'], default=None)
    nav = next((r for r in load if r['nav'] and r['n'] > 1 and r not in lw and 'opacity' in r['move']), None)
    main = next((r for r in load if r['media'] and ('clip' in r['move'] or 'scale' in r['move'])), None)
    main = main or max((r for r in load if r['tag'] != 'span' and r['n'] == 1 and r['h'] > .4 * r['screen'][1] and r['w'] > .5 * r['screen'][0]), key=lambda r: (r['h'], max(m['dur'] for m in r['move'].values())), default=None)
    block = max((r for r in view if set(r['move']) == {'opacity'}), key=lambda r: r['h'], default=None)
    bar = next((r for r in view if r['fixed'] and 'y' in r['move']), None)
    cross = max((r for r in R if r.get('cross')), key=lambda r: abs(np.subtract(*r['move']['y']['px'])), default=None)
    T, why = [], []

    def add(name, what, r, **k):
        if r is None or not what:
            return
        row = dict(name=name, what=', '.join(what) if isinstance(what, list) else what, on=r['trigger'], **k)
        if r['delay'] > .06:
            row['delay'] = round(r['delay'], 2)
        if row['on'] == 'view':
            row['at'] = round(min(1.0, r['at']), 2)
        T.append(dict(row, parts=_parts(r)))
        why.append((name, r['text'][:40]))
    spread = lambda r: {} if r is None or 'stagger' not in r else {'total': round(r['stagger']['total'], 2)} if 'total' in r['stagger'] else {'step': round(r['stagger']['each'], 3)} if abs(r['stagger']['each']) > .005 else {}
    add('navigation', P['nav'], nav, together=True, **spread(nav))
    add('headline', P['title'], title, split='words', **spread(title))
    add('intro text', P['lead'], lead, split='words', **spread(lead))
    add('main picture', P['main'], main)
    add('small headings', P['labels'], label, split='words', **spread(label))
    add('running text', P['texts'], text, split='words', **spread(text))
    add('blocks', P['blocks'], block)
    if bar and P['header']:
        add('header leaves', P['header'], bar)
        T[-1].update(on='scroll down', after=int(bar['y']))
        T[-1].pop('at'), T[-1].pop('delay', None)
    if cross and P['pictures']:
        s = cross['move'].get('scale', dict(v=(1, 1)))['v'][0]
        lo, hi = cross['cross']
        if lo * hi > 0:                                                # centred with top: 50% and -50%: only the travel around that counts
            lo, hi = (lo - hi) / 2, (hi - lo) / 2
        still = [P['main']] if stages else []                          # the held picture has its own motion
        what = [q for q in P['pictures'] if not any(q.startswith(m + ' ') or q == m for m in still if m)]
        # a picture needs spare height for the drift, or its edge shows
        T.append({'name': 'pictures drift', 'what': ', '.join(what), 'on': 'crossing the screen', 'from': round(lo, 1), 'to': round(hi, 1),
                  'scale': max(round(s, 2), round(1 + 2 * max(abs(lo), abs(hi)) / 100, 2))})
        why.append(('pictures drift', cross['text'] or 'main picture'))
    stage = max(stages, key=lambda s: s['height'] * (1 + (s['pin'] or 0)), default=None)
    if stage and P['main']:
        g = stage.get('grow', {})
        row = {'name': 'main picture holds', 'what': P['main'], 'on': 'held', 'height': stage['height'], 'top': stage['top'], 'for': stage['pin'] or 0}
        T.append(dict(row, **{k: g[k] for k in ('inset', 'corner', 'in', 'out') if k in g}))
        why.append(('main picture holds', 'section %d' % stage['id']))
    z = next((z for z in zones if 'on' in z), None)
    if z and P['main'] and P.get('accent') and len(P.get('next', [])) > 1:
        # the colour itself belongs to the new page; when and how fast it switches belongs to the motion
        row = {'name': 'page colour', 'on': 'page colour', 'until': P['next'][1], 'at': z['at'], 'seconds': z['dur'], 'paper': P['accent'][0], 'ink': P['accent'][1]}
        T.append(dict(row, **({'what': P['main'], 'held': z['held']} if 'held' in z and stage else {'what': P['next'][0]})))
        why.append(('page colour', 'page background'))
    return T, why


def script(T, source):
    row = lambda r: '  ' + json.dumps(r, ensure_ascii=False)
    return f'// Motion measured on {source} by MotionK. Edit the table; times are in seconds.\nconst MOTION = [\n' + ',\n'.join(map(row, T)) + '\n];\n\n' + \
        Path(HERE, 'runtime.js').read_text(encoding='utf-8')
