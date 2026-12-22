"""Put one website's motion on another page.

The rules from `recipe` are matched to the new page by the part an element plays (navigation, headline, main picture,
running text further down, ...), not by its name or size. The result is one plain script: a table a person can edit,
and a short player without any library."""
import json
import os
from pathlib import Path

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
  for (const k in out) if (Array.isArray(out[k])) out[k] = [...new Set(out[k])];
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
            out['inset'] = ' '.join(f'{abs(round(v))}%' for v in m['v'][k][:4])
    return out


def _parts(r):
    """Properties that share timing and curve move together."""
    fam = {}
    for p, m in r['move'].items():
        fam.setdefault((m['dur'], m['ease']), []).append(p)
    names, a, b = dict(clip='inset'), _side(r, 0), _side(r, 1)
    pick = lambda d, ps: {names.get(p, p): d[names.get(p, p)] for p in ps}
    return {('and'.join(ps)): {'from': pick(a, ps), 'to': pick(b, ps), 'seconds': round(d, 2), 'ease': e} for (d, e), ps in fam.items()}


def plan(R, P):
    """Rules + roles of the new page -> the table the player reads, and what each row came from."""
    says = lambda r: r['clip'] and r['tag'] == 'span' and 'y' in r['move'] and (r['n'] > 1 or r['words'] == 1)
    big = lambda rs: max(rs, key=lambda r: r['font'], default=None)
    load, view = [r for r in R if r['trigger'] == 'load'], [r for r in R if r['trigger'] == 'view']
    lw, vw = [r for r in load if says(r)], [r for r in view if says(r)]
    title, text = big(lw), big(vw)
    lead = big([r for r in lw if r is not title]) or title
    label = min(vw, key=lambda r: r['font'], default=None)
    nav = next((r for r in load if r['nav'] and r['n'] > 1 and r not in lw and 'opacity' in r['move']), None)
    main = next((r for r in load if r['media'] and ('clip' in r['move'] or 'scale' in r['move'])), None)
    block = max((r for r in view if set(r['move']) == {'opacity'}), key=lambda r: r['h'], default=None)
    bar = next((r for r in view if r['fixed'] and 'y' in r['move']), None)
    cross = next((r for r in R if r.get('cross')), None)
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
    spread = lambda r: {} if r is None or 'stagger' not in r else {'total': round(r['stagger']['total'], 2)} if 'total' in r['stagger'] else {'step': round(r['stagger']['each'], 3)}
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
        T.append({'name': 'pictures drift', 'what': ', '.join(P['pictures']), 'on': 'crossing the screen', 'from': cross['cross'][0], 'to': cross['cross'][1], 'scale': round(s, 2)})
        # a picture needs spare height for the drift, or its edge shows
        T[-1]['scale'] = max(T[-1]['scale'], round(1 + 2 * max(map(abs, cross['cross'])) / 100, 2))
        why.append(('pictures drift', cross['text'] or 'main picture'))
    return T, why


def script(T, source):
    row = lambda r: '  ' + json.dumps(r, ensure_ascii=False)
    return f'// Motion measured on {source} by MotionK. Edit the table; times are in seconds.\nconst MOTION = [\n' + ',\n'.join(map(row, T)) + '\n];\n\n' + \
        Path(HERE, 'runtime.js').read_text(encoding='utf-8')
