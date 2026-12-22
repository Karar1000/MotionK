"""Put one website's motion on another page.

The rules from `recipe` are matched to the new page by the part an element plays (navigation, headline, main picture,
running text further down, ...), not by its name or size. The result is one plain script: a table a person can edit,
and a short player without any library.

  python -m motiontrack.web.transfer https://example.com my_page.html out --check

writes out/motion.js (add it at the end of the page), out/page.html (the page with it, to look at) and out/transfer.json
(what was carried over, what was found but not used, and with --check how the new page measures against the site)."""
import argparse
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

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
  const mark = head && [...head.querySelectorAll('*')].find(e => !e.children.length && !links.some(l => l.contains(e)) && (e.textContent.trim() || e.matches('svg,img'))); out.logo = mark && name(mark);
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


SCREEN = (1440, 900)


def _address(page):
    return str(page) if '://' in str(page) else Path(page).resolve().as_uri()


def roles(page_path, size=(1440, 900)):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        page = b.new_page(viewport=dict(width=size[0], height=size[1]))
        page.goto(_address(page_path))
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
        elif p in ('opacity', 'scale', 'scaleY'):
            out[p] = abs(round(float(m['v'][k]), 2))
        elif p == 'rotate':
            out[p] = f"{m['v'][k]:.1f}deg"
        elif p == 'shape' and m['form'].startswith('polygon('):         # corners in px: as a share of the screen they were measured on
            v, unit = m['v'][k], [u.endswith('px') for u in m['form'][8:-1].replace(',', ' ').split()]
            out[p] = 'polygon(' + ', '.join(' '.join(f'{v[i + j] / (SCREEN[j] if unit[i + j] else 1) * (100 if unit[i + j] else 1):.0f}%' for j in (0, 1)) for i in range(0, len(v), 2)) + ')'
        elif p == 'clip':
            out['inset'] = ' '.join(f'{round(v) or 0}%' for v in m['v'][k][:4])
    return out


def _parts(r):
    """Properties that share timing and curve move together."""
    fam = {}
    for p, m in r['move'].items():
        same = next((k for k in fam if k[1] == m['ease'] and abs(k[0] - m['dur']) < .035), (m['dur'], m['ease']))      # a frame apart is the same
        fam.setdefault(same, []).append(p)
    names, a, b = dict(clip='inset'), _side(r, 0), _side(r, 1)
    pick = lambda d, ps: {names.get(p, p): d[names.get(p, p)] for p in ps}
    return {('and'.join(ps)): {'from': pick(a, ps), 'to': pick(b, ps), 'seconds': round(d, 2), 'ease': e} for (d, e), ps in fam.items()}


def plan(R, P, stages=(), zones=()):
    """Rules + roles of the new page -> the table the player reads, and what each row came from."""
    says = lambda r: r['tag'] == 'span' and (r['clip'] and 'y' in r['move'] or 'clip' in r['move']) and (r['n'] > 1 or r['words'] == 1)
    big = lambda rs: max(rs, key=lambda r: r['font'], default=None)
    load, view = [r for r in R if r['trigger'] == 'load'], [r for r in R if r['trigger'] == 'view']
    lw, vw = [r for r in load if says(r)], [r for r in view if says(r)]
    title, text = big(lw), big([r for r in vw if r['n'] > 5]) or big(vw)      # running text is more than a few words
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
        why.append((name, r['text'][:40], next(k for k, q in enumerate(R) if q is r)))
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
        why.append(('pictures drift', cross['text'] or 'main picture', next(k for k, q in enumerate(R) if q is cross)))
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


PACES = ((10.0, 2.4), (15.0, 3.2))                                     # length and start of the scroll in the two recordings, s


def _study(first, again, mouse, size):
    """Two recordings at two scroll speeds and two with a mouse -> (rules, held sections, page colours, hover)."""
    from .hover import hover_rules
    from .recipe import facts, rules, settle
    from .stages import find_stages, find_zones
    from .triggers import Take, find
    A, B = Take(first), Take(again)
    M = find(A, B)
    R = settle(rules(A, M, facts(os.path.join(first, 'still.html'), {m['id'] for m in M}, size)))
    S = find_stages(A, B)
    return R, S, find_zones(A, B, S), hover_rules(*mouse, size) if mouse else {}


def _record(url, out, scroll, hover, size, fps, say):
    """The site or page at `url`, recorded as `_study` wants it. Everything after the first recording runs from the saved copy."""
    from .hover import record as record_mouse
    from .recorder import record_page, replay_bundle
    from .replica import scroll_inputs
    first, again = os.path.join(out, 'first'), os.path.join(out, 'again')
    (s1, a1), (s2, a2) = PACES
    how = dict(collect_hints=False, watch=True, pictures=False)
    wheel = lambda s, a: scroll_inputs(s, fps, scroll, a, size, glide=True)      # like a trackpad: a page that does not smooth its scrolling would jump past the places that count
    record_page(url, first, fps=fps, frame_count=int(s1 * fps), viewport=size, inputs=wheel(s1, a1), **how)
    say('Recording it again, scrolled slower' + (' and with a mouse' if hover else ''))
    local = url if url.startswith('file:') else None                   # a local page has no saved network traffic to play back
    with ThreadPoolExecutor(2) as pool:
        mouse = pool.submit(record_mouse, first, out, fps, 6, 3000, say, local, size) if hover else None
        if local:
            record_page(url, again, fps=fps, frame_count=int(s2 * fps), viewport=size, inputs=wheel(s2, a2), **how)
        else:
            replay_bundle(first, again, inputs=wheel(s2, a2), frame_total=int(s2 * fps), **how)
        return first, again, mouse.result() if mouse else []


def table(study, P):
    from .hover import hover_rows
    R, S, Z, H = study
    T, why = plan(R, P, S, Z)
    return T + hover_rows(H, P), why


def differences(T, U):
    """Where two tables disagree: [(row, value, wanted, got)]. Times within 0.04 s and sizes within 5% count as the same."""
    def flat(v, at=''):
        for k, x in v.items() if isinstance(v, dict) else enumerate(v):
            if isinstance(x, (dict, list, tuple)):
                yield from flat(x, f'{at}{k}.')
            else:
                yield f'{at}{k}', x
    num = lambda x: float(x.rstrip('%px')) if isinstance(x, str) and x.rstrip('%px').lstrip('-').replace('.', '', 1).isdigit() else x
    got, out = {r['name']: r for r in U}, []
    for r in T:
        if r['name'] not in got:
            out.append((r['name'], 'whole row', 'there', 'missing'))
            continue
        b = dict(flat(got[r['name']]))
        for k, v in flat(r):
            x, y = num(v), num(b.get(k))
            if isinstance(x, (int, float)) and isinstance(y, (int, float)) and not isinstance(x, bool):
                if abs(x - y) > max(.04, .05 * abs(x)):
                    out.append((r['name'], k, v, b[k]))
            elif x != y and not (k.endswith('ease') and str(v).startswith('cubic') and str(b.get(k)).startswith('cubic')):
                out.append((r['name'], k, v, b.get(k)))
    return out


def carry(url, page, out, scroll=4500, hover=True, check=False, size=(1440, 900), fps=30, say=lambda text: None):
    """The motion of the site at `url` on `page` (a file, or the address of a running page). Returns what is in out/transfer.json."""
    from .recipe import tell
    os.makedirs(out, exist_ok=True)
    say('Recording the site')
    takes = _record(url, os.path.join(out, 'site'), scroll, hover, size, fps, say)
    say('Working out the rules')
    study, P = _study(*takes, size), roles(page, size)
    T, why = table(study, P)
    code = script(T, urlsplit(url).hostname or 'a local page')
    Path(out, 'motion.js').write_text(code, encoding='utf-8')
    used = {w[2] for w in why if len(w) > 2}
    r = dict(url=url, page=str(page), rows=[t['name'] for t in T], table=T, not_used=[tell(q) for k, q in enumerate(study[0]) if k not in used])
    if '://' not in str(page):
        html, base = Path(page).read_text(encoding='utf-8'), Path(page).resolve().parent.as_uri() + '/'
        head = html.lower().find('<head>')
        html = html[:head + 6] + f'<base href="{base}">' + html[head + 6:] if head >= 0 else f'<base href="{base}">' + html
        end = html.lower().rfind('</body>')
        end = end if end >= 0 else len(html)
        shown = Path(out, 'page.html')
        shown.write_text(html[:end] + '<script>\n' + code.replace('</script', '<\\/script') + '\n</script>\n' + html[end:], encoding='utf-8')
        if check:
            say('Measuring the new page the same way')
            back = _study(*_record(shown.resolve().as_uri(), os.path.join(out, 'check'), scroll, hover, size, fps, say), size)
            r['differences'] = differences(T, table(back, P)[0])
    Path(out, 'transfer.json').write_text(json.dumps(r, indent=1, ensure_ascii=False, default=float), encoding='utf-8')
    return r


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('url', help='the site whose motion to take')
    ap.add_argument('page', help='the page to put it on: an .html file, or the address of a running page')
    ap.add_argument('out')
    ap.add_argument('--scroll', type=int, default=4500, help='how far down the site to look, px')
    ap.add_argument('--no-hover', action='store_true', help='leave out what the mouse does')
    ap.add_argument('--check', action='store_true', help='measure the finished page the same way and list what differs')
    o, t0 = ap.parse_args(), time.time()
    r = carry(o.url, o.page, o.out, o.scroll, not o.no_hover, o.check, say=lambda t: print(f'{time.time() - t0:5.0f}s {t}', flush=True))
    print(f'{time.time() - t0:5.0f}s carried over: ' + (', '.join(r['rows']) or 'nothing'))
    print('not used:' + ''.join('\n  ' + q for q in r['not_used'][:12]) if r['not_used'] else 'everything found was used')
    if 'differences' in r:
        print('the new page measures the same' if not r['differences'] else 'differs:' + ''.join(f'\n  {n}: {k} should be {a}, is {b}' for n, k, a, b in r['differences']))


if __name__ == '__main__':
    main()
