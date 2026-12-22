"""What waits for what while a page opens.

Times alone cannot tell. A picture that starts when the headline is done may be waiting for the headline, or both may be
running on the clock and meet by chance. So we ask the page: play the recording again with one part changed, and see
what moves along with it.

  longer   the part gets twice as many words or items, before the page's own scripts run
  slower   the part's own animations run at half speed (only CSS and WAAPI; other libraries do not notice). A page that
           plays one of our tables works out its times before anything runs, so there the table is changed instead

What does not move is on the clock. What moves is tied to that part, and across the answers only one point of it fits:
when it begins, when its last piece begins, when it looks finished (95 % there), when it ends, or a share of its way."""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

import numpy as np

from .recipe import facts, rules, settle
from .recorder import record_page, replay_bundle
from .replica import EASES, bezier
from .triggers import Take, find

MARKS = ('ends', 'arrives', 'last begins', 'begins')

CHANGE = r"""(() => { const ask = ASK, bare = s => (s || '').replace(/\s+/g, ''), short = e => (e.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 40);
  if (ask.how === 'longer') document.addEventListener('readystatechange', () => {
    if (document.readyState !== 'interactive' || window.__asked) return; window.__asked = 1;
    const says = e => { const s = bare(e.textContent); let at = 0; return ask.text.every((p, k) => { const i = s.indexOf(p, at); at = i + p.length; return k ? i >= 0 : i === 0; }); };
    const same = [...document.body.querySelectorAll('*')].filter(e => !e.matches('script,style') && says(e)), e = same[same.length - 1]; if (!e) return;       // the innermost that says all of it
    const kids = [...e.childNodes].filter(n => n.nodeType !== 3 || n.data.trim());
    if (kids.length === 1 && kids[0].nodeType === 3) kids[0].data = kids[0].data.trim() + ' ' + kids[0].data.trim(); else kids.forEach(n => e.append(' ', n.cloneNode(true)));
  }, true);
  else { const done = new WeakSet(), hit = e => e && ask.names.some(([t, c, s]) => e.tagName.toLowerCase() === t && (typeof e.className === 'string' ? e.className.trim().split(/\s+/)[0] : '') === c && short(e) === s);
    const slow = () => { for (const a of document.getAnimations()) if (!done.has(a) && a.effect && !a.effect.pseudoElement && hit(a.effect.target)) { done.add(a); a.playbackRate *= .5; } };
    if (window.Animation) for (const k of ['play']) { const f = Animation.prototype[k]; Animation.prototype[k] = function () { const r = f.call(this); slow(); return r; }; }
    const f = Element.prototype.animate; Element.prototype.animate = function (...a) { const r = f.apply(this, a); slow(); return r; };
    (function each() { slow(); requestAnimationFrame(each); })(); }
})()"""


def curve(name):
    if name in EASES:
        return EASES[name]
    if name and name.startswith('cubic-bezier'):
        return lambda p: bezier([float(v) for v in name[13:-1].split(',')], p)
    return lambda p: p


def marks(r):
    """The four points in time of a part that something else can wait for."""
    lead = max(r['move'].values(), key=lambda m: m['dur'])
    p = np.linspace(0, 1, 401)
    seen = float(p[np.argmax(np.asarray(curve(lead['ease'])(p)) >= .95)])
    last = r['delay'] + max(0, r['total'])
    return {'begins': r['delay'], 'last begins': last, 'arrives': last + seen * lead['dur'], 'ends': last + lead['dur']}


def opening(bundle, size=(1440, 900)):
    """The parts that move while the page opens, before anyone scrolls."""
    T = Take(bundle)
    M = [m for m in find(T, T) if m['start'] < T.scrolls - 2 * T.dt and m['trigger'] == 'load' and m['j'] < T.F - 2]
    F = facts(os.path.join(bundle, 'still.html'), {m['id'] for m in M}, size) if M else {}
    for m in M:                                                        # what the page took away again (split lines, mostly) is known from the recording only
        if m['id'] not in F:
            up, i = [], m['id']
            while T.names[i][3] >= 0 and len(up) < 12:
                i = T.names[i][3]
                up.append(i)
            b = T.box(m['id'], m['j'])[0] or (0, 0, 0, 0)
            F[m['id']] = dict(tag=T.names[m['id']][0], font=0, clip=False, up=up, w=b[2], h=b[3], words=len(T.names[m['id']][2].split()), media=False, nav=False, fixed=False)
    R = settle(rules(T, M, F))
    for r in R:
        r['names'] = [T.names[i][:3] for i in r['ids']]
        r['whole'] = ''.join(''.join(n[2].split()) for n in r['names'])
    return R, T.dt


def _same(R, Q):
    """Which part of R is which part of Q: the same kind of thing, moving in the same way, saying (the start of) the same."""
    out, free = {}, set(range(len(Q)))
    kind = lambda r: (r['tag'], r['names'][0][1], tuple(sorted(r['move'])), round(r['font']))
    for i, r in enumerate(R):
        fit = [j for j in free if kind(Q[j]) == kind(r) and Q[j]['whole'][:24] == r['whole'][:24]]
        if fit:
            out[i] = min(fit, key=lambda j: (abs(j - i), j))
            free.discard(out[i])
    return out


def ask(first, out, seconds, size=(1440, 900), fps=30, say=lambda text: None):
    """Plays a recording again without scrolling, once as it is and once per question: [(part, how, its parts then)]."""
    url = json.loads(Path(first, 'replay.json').read_text(encoding='utf-8'))['url']
    how = dict(collect_hints=False, watch=True, pictures=False)

    def play(k, q=None):
        d = os.path.join(out, f'ask{k}')
        ours = q and q['how'] == 'slower' and url.startswith('file:') and _slower(url, q['role'], k)
        change = CHANGE.replace('ASK', json.dumps(q)) if q and not ours else None
        if url.startswith('file:'):
            record_page(ours or url, d, fps=fps, frame_count=int(seconds * fps), viewport=size, change=change, **how)
        else:
            replay_bundle(first, d, inputs=[], frame_total=int(seconds * fps), change=change, **how)
        return opening(d, size)[0]
    R = play(0)
    todo = []
    for i, r in enumerate(R):
        if any(q is not r and q['delay'] > r['delay'] - .5 / fps for q in R):
            if r['whole']:
                todo.append((i, 'longer', dict(how='longer', text=[''.join(n[2].split()) for n in r['names'] if n[2].strip()])))
            todo.append((i, 'slower', dict(how='slower', names=r['names'], role='bar leaves' if r['names'][0][1] == 'bar-holder' else role(r))))
    say(f'{len(R)} parts; asking the page {len(todo)} questions')
    try:
        with ThreadPoolExecutor(4) as pool:
            return [(None, 'as it is', R)] + list(pool.map(lambda t: (t[1][0], t[1][1], play(t[0] + 1, t[1][2])), enumerate(todo)))
    finally:
        for k in range(len(todo) + 1):
            _beside(url, k).unlink(missing_ok=True) if url.startswith('file:') else None


def _beside(url, k):
    p = Path(url2pathname(urlsplit(url).path))
    return p.with_name(f'{p.stem}.ask{k}.html')


def _slower(url, name, k):
    """A page that plays one of our tables, with one row taking twice as long, saved beside it. None: not such a page."""
    page = Path(url2pathname(urlsplit(url).path)).read_text(encoding='utf-8')
    at = page.find('const MOTION = [')
    if at < 0:
        return None
    rows, end = json.JSONDecoder().raw_decode(page, at + 15)
    row = next((r for r in rows if r.get('name') == name), None)
    if row is None:
        return None
    for p in row['parts'].values():
        p['seconds'] *= 2
    f = _beside(url, k)
    f.write_text(page[:at + 15] + json.dumps(rows) + page[end:], encoding='utf-8')
    return f.as_uri()


def read(answers, dt=1 / 30):
    """What every part waits for: [{part, after, mark, wait, sure}]. `after` None: the clock, counted from the opening.

    sure  'asked'     it was tested: something before it changed, and it moved along or stayed
          'measured'  nothing before it could be changed: the nearest point in time, a guess
          'unknown'   it moved, but no single point of another part explains every answer"""
    R, tol = answers[0][2], 1.6 * dt
    seen = [(i, how, Q, _same(R, Q)) for i, how, Q in answers]
    at = [{a: marks(Q[j]) for a, j in S.items()} for _, _, Q, S in seen]
    told = [k for k, (i, how, Q, S) in enumerate(seen) if i is not None and i in at[k] and
            max(abs(at[k][i][m] - at[k][i]['begins'] - at[0][i][m] + at[0][i]['begins']) for m in MARKS) > tol]       # the change took
    out = []
    for b in range(len(R)):
        ks = [0] + [k for k in told if b in at[k] and seen[k][0] != b]
        sb = np.array([at[k][b]['begins'] for k in ks])
        fit = []
        for a in range(len(R)):
            if a == b or at[0][a]['begins'] > sb[0] + .5 * dt:
                continue
            tie = at[0][a]['begins'] >= sb[0] - .5 * dt                 # they start together: only a change in one that moves the other tells who waits
            if tie and not any(seen[k][0] == a and b in at[k] and abs(at[k][b]['begins'] - sb[0]) > tol for k in ks):
                continue
            for m in MARKS:
                if all(a in at[k] for k in ks) and not (tie and m == 'begins'):
                    lag = sb - [at[k][a][m] for k in ks]
                    if np.ptp(lag) <= tol:
                        fit.append((abs(float(np.median(lag))), MARKS.index(m), a, m, float(np.median(lag))))
            if all(a in at[k] for k in ks):                            # a share of its way: only told apart from a pause if it once took longer
                span = np.array([at[k][a]['ends'] - at[k][a]['last begins'] for k in ks])
                share = (sb - [at[k][a]['last begins'] for k in ks]) / span
                if np.ptp(span) > tol and np.ptp(share) * span.min() <= tol and .05 < np.median(share) < .95:
                    fit.append((tol, len(MARKS), a, 'under way', float(np.median(share))))
        tried = [k for k in ks[1:] if at[0][seen[k][0]]['begins'] < sb[0] + .5 * dt]
        row = dict(part=b, after=None, mark=None, wait=float(sb[0]), sure='asked' if tried else 'measured')
        if np.ptp(sb) > tol or not tried:
            if fit:
                _, _, a, m, lag = min(fit)
                row.update(after=a, mark=m, wait=lag)
            elif np.ptp(sb) > tol:
                row['sure'] = 'unknown'
        out.append(row)
    return out


def tell(R, C):
    name = lambda r: f"{r['n']}x {r['tag']}{'.' + r['names'][0][1] if r['names'][0][1] else ''} {r['text'][:22]!r}"
    when = lambda c: f"the clock, {c['wait']:.2f} s" if c['after'] is None else f"{name(R[c['after']])} {c['mark']}, " + (f"{c['wait']:.0%} of its time" if c['mark'] == 'under way' else f"{c['wait']:+.2f} s")
    return [f"{name(R[c['part']]):44} waits for {when(c)}  ({c['sure']})" for c in C]


# ---- the score: what waits for what, without times, sizes or numbers of pieces

def role(r):
    """What a part is for a person who looks at the page."""
    big = r['fixed'] and r['w'] >= .95 * r['screen'][0] and r['h'] >= .95 * r['screen'][1]
    if big and ('shape' in r['move'] or 'opacity' in r['move'] and r['move']['opacity']['v'][1] < .05):
        return 'curtain'
    if not r['whole'] and 'scaleY' in r['move']:
        return 'bar'
    if r['whole'] and r['font'] >= 40:
        return 'headline'
    if r['nav'] and r['n'] > 1 and r['whole']:
        return 'navigation'
    if r['n'] == 1 and r['fixed'] and r['h'] < 80 and {'y', 'clip'} & set(r['move']):
        return 'logo'
    if r['media'] and r['w'] > .5 * r['screen'][0]:
        return 'picture'
    if r['whole'] and (r['n'] > 1 or len(r['text'].split()) > 3):
        return 'intro text'
    return None


def score(R, C):
    """The parts of an opening by role, in the order they set off, each tied to another part that is also in the score."""
    pick, taken = {}, {}
    for i in sorted(range(len(R)), key=lambda i: (R[i]['delay'], i)):
        k = role(R[i])
        if k and k not in taken:
            taken[k], pick[i] = i, k
    curtain = taken.get('curtain')
    for i, r in enumerate(R):                                          # what leaves together with the curtain is what stood on it
        if curtain is not None and i not in pick and not r['whole'] and 'opacity' in r['move'] and r['move']['opacity']['v'][1] < .05 and abs(r['delay'] - R[curtain]['delay']) < .05 and 'bar' in taken:
            pick[i] = 'bar leaves'
            break
    by, out = {c['part']: c for c in C}, []
    for i in sorted(pick, key=lambda i: (R[i]['delay'], i)):
        c = by[i]
        a, m, sure = c['after'], c['mark'], c['sure']
        while a is not None and a not in pick:                         # the part it waited for is not in the score: wait for what that one waited for
            a, m, sure = by[a]['after'], by[a]['mark'], 'measured'
        r, row = R[i], dict(role=pick[i], part=i, pieces=R[i]['n'], sure=sure)
        if a is not None:
            A, late = marks(R[a]), R[i]['delay']
            lead = max(R[a]['move'].values(), key=lambda q: q['dur'])
            into = (late - A['last begins']) / lead['dur']
            row['after'] = pick[a]
            if R[a]['n'] > 1 and abs(late - A['last begins'] - R[a]['each']) < .034 and R[a]['each'] > .03:
                row['mark'] = 'next'                                   # the wave goes on: as if it were the next piece
            elif m in ('begins', 'last begins') and abs(late - A[m]) < .034:
                row['mark'] = m
            elif m == 'under way' or sure != 'asked' and .05 < into < .95:
                row['mark'], row['done'] = 'under way', round(float(curve(lead['ease'])(np.array([into]))[0]), 2)
            else:
                row['mark'], row['wait'] = m, round(late - A[m], 3)
        else:
            row['wait'] = round(max(0.0, r['delay']), 3)
        if r['n'] > 1:
            row.update({'total': r['stagger']['total']} if 'total' in r['stagger'] else {'step': round(r['stagger']['each'], 3)})
        row['move'] = r['move']
        out.append(row)
    return out


def feel(S):
    """How one piece picks up speed and comes to rest, taken from the part a reader looks at first."""
    r = next((r for k in ('headline', 'intro text', 'picture', 'navigation') for r in S if r['role'] == k), S[0])
    m = max(r['move'].values(), key=lambda m: m['dur'])
    return dict(seconds=m['dur'], ease=m['ease'])


def manner(R):
    """How a site moves its things, by role: the path, the pieces (words or lines), the rhythm and the speed. Not when."""
    out = {}
    for r in sorted(R, key=lambda r: r['delay']):
        k = role(r)
        if k is None and not r['whole'] and r['w'] > .4 * r['screen'][0] or k is None and 'clip' in r['move'] and r['w'] > .5 * r['screen'][0]:
            k = 'picture'
        slow = lambda v: max(m['dur'] for m in v['move'].values())
        if k in ('headline', 'intro text', 'navigation', 'picture') and (k not in out or k == 'picture' and slow(r) > slow(out[k])):      # a picture often sits in two moving boxes: the slow one is seen
            row = dict(move=r['move'], unit='words' if r['n'] > 1 and len(r['text'].split()) <= 1.3 * r['n'] else 'lines', pieces=r['n'])
            if r['n'] > 1:
                row.update({'total': r['stagger']['total']} if 'total' in (r['stagger'] or {}) else {'step': round(max(0.0, r['each']), 3)})
            out[k] = row
    return out


def swap(S, M):
    """The order and the links of the score S, moved in the manner M of another site. What M does not have borrows from its
    headline; the curtain keeps its own way. A picture that only M moves comes in with the first text."""
    out, base = [], M.get('headline') or M.get('intro text')
    for s in S:
        m = M.get(s['role']) or (base if s['role'] in ('headline', 'intro text', 'navigation', 'logo') else None)
        if s['role'] == 'navigation' and m is base and m and not {'opacity', 'clip'} & set(m['move']):
            m = None                                                   # nothing would hide the links before their turn
        t = {k: v for k, v in s.items() if m is None or k not in ('step', 'total', 'move')}
        if m:
            t.update({k: m[k] for k in ('move', 'unit', 'step', 'total') if k in m})
            if s['role'] == 'logo':
                t = {k: v for k, v in t.items() if k not in ('unit', 'step', 'total')}
        if t.get('mark') == 'next':                                    # the pause between two parts is order, not manner
            was = next(q for q in S if q['role'] == s['after'])
            t.update(mark='last begins', wait=round(was.get('step') or was.get('total', 0) / max(1, was['pieces'] - 1), 3))
        out.append(t)
    text = next((s['role'] for s in S if s['role'] in ('intro text', 'headline')), None)
    if 'picture' in M and text and all(s['role'] != 'picture' for s in S):
        out.append(dict(role='picture', part=None, pieces=1, sure='measured', after=text, mark='begins', move=M['picture']['move']))
    return out


def apart(S, T):
    """How differently two scores move the same parts, 0..1: the furthest a piece is from where the other would have it,
    as a share of its whole way. Under a tenth nobody sees which is which."""
    t, out = np.linspace(0, 3, 181), {}
    def way(m, p):
        q = m[p]
        a, b = (np.ravel(np.asarray(v, float)) for v in (q['own'] if q.get('own') is not None and p in 'xy' else q['v']))
        return a[None] + (b - a)[None] * np.asarray(curve(q['ease'])(np.clip(t / q['dur'], 0, 1)))[:, None]
    for s in S:
        o = next((q for q in T if q['role'] == s['role']), None)
        if o is None:
            continue
        a, b = s['move'], o['move']
        d = 1.0 if set(a) != set(b) or s.get('unit', 'lines') != o.get('unit', 'lines') else 0.0
        for p in set(a) & set(b) if not d else ():
            x, y = way(a, p), way(b, p)
            if x.shape == y.shape:
                d = max(d, float((np.abs(x - y).max(0) / np.maximum(np.abs(x[0] - x[-1]), 1e-6))[np.abs(x[0] - x[-1]) > 1e-6].max(initial=0)))
        out[s['role']] = round(min(d, 1.0), 2)
    return out


def cast(S, P, other=None):
    """A score on a page with the roles P -> rows for the player. `other`: another site's feel. Durations change in proportion
    and everything that waits moves along; the order, the rhythm (step, pauses) and the paths stay."""
    from .transfer import _parts
    home, what = feel(S), {'headline': P.get('title'), 'intro text': next((q for q in P.get('lead', []) if q != P.get('title')), None), 'navigation': ', '.join(P.get('nav', [])),
                           'logo': P.get('logo'), 'picture': P.get('main'), 'curtain': 'curtain', 'bar': 'bar', 'bar leaves': 'bar'}
    rows, gone = [], {}
    for s in S:
        if not what.get(s['role']):
            gone[s['role']] = s
            continue
        parts = _parts(dict(move=s['move']))
        if other and s['role'] != 'bar':                               # how long a page takes to load is a pause, not a feel
            for p in parts.values():
                share = p['seconds'] / home['seconds']
                p.update(seconds=round(share * other['seconds'], 3), ease=other['ease'] if p['ease'] == home['ease'] or share > .5 else p['ease'])
        row = {'name': s['role'], 'what': what[s['role']], 'on': 'load', **{k: s[k] for k in ('after', 'mark', 'done', 'wait', 'total', 'step') if k in s}, 'parts': parts}
        while row.get('after') in gone:
            g = gone[row['after']]
            row.update({k: g.get(k) for k in ('after', 'mark', 'done', 'wait')})
        if s['role'] in ('curtain', 'bar', 'bar leaves'):
            row['make'] = s['role']
        elif s['role'] in ('headline', 'intro text'):
            row['split'] = s.get('unit', 'lines')
        elif s['role'] == 'navigation':
            row['together'] = True
        elif s['role'] == 'logo' and not {'opacity', 'clip'} & set(s['move']):
            row['split'] = 'lines'                                     # behind a mask, or it would stand there before its turn
        rows.append({k: v for k, v in row.items() if v is not None})
    return rows


def due(s, S, parts):
    """When a part of the score S should set off, given what the others did: {role: part}. None: the one it waits for is not there."""
    if 'after' not in s:
        return s.get('wait', 0.0)
    a, was = parts.get(s['after']), next(q for q in S if q['role'] == s['after'])
    if a is None:
        return None
    m = marks(a)
    if s['mark'] == 'next':
        return m['last begins'] + (was.get('step') or was.get('total', 0) / max(1, was['pieces'] - 1)) + s.get('wait', 0)
    if s['mark'] == 'under way':
        lead, p = max(a['move'].values(), key=lambda q: q['dur']), np.linspace(0, 1, 401)
        return m['last begins'] + float(p[np.argmax(np.asarray(curve(lead['ease'])(p)) >= s['done'])]) * lead['dur']
    return m[s['mark']] + s.get('wait', 0)


def _blur(s, parts):
    """How exactly the end of what s waits for can be seen: a soft landing covers its last ten-thousandth in more than a frame."""
    if s.get('mark') != 'ends':
        return 0.0
    lead, p = max(parts[s['after']]['move'].values(), key=lambda q: q['dur']), np.linspace(0, 1, 2001)
    return lead['dur'] * (1 - float(p[np.argmax(np.asarray(curve(lead['ease'])(p)) >= .9999)]))


def compare(S, answers, other=None, dt=1 / 30):
    """Is a score S alive on another page? `answers` are that page's: as it is, and with each part longer or slower.
    A link holds if it predicts the start in every one of them. [(role, what, wanted, got, ok)]"""
    R = answers[0][2]
    who = {s['role']: s['part'] for s in score(R, read(answers, dt))}
    runs = [{r: Q[S_[i]] for r, i in who.items() if i in S_} for _, _, Q in answers for S_ in [_same(R, Q)]]
    home, new, p, out = feel(S), other or feel(S), np.linspace(0, 1, 101), []
    for s in S:
        r = runs[0].get(s['role'])
        if r is None:
            out.append((s['role'], 'there', True, False, False))
            continue
        off = [(abs(q[s['role']]['delay'] - due(s, S, q)), 1.6 * dt + _blur(s, q)) for q in runs if s['role'] in q and due(s, S, q) is not None]
        out.append((s['role'], 'link, off by at most', 0.0, round(max(d for d, _ in off), 3) if off else None, len(off) > len(runs) / 2 and all(d < tol for d, tol in off)))
        for k, got in (('step', r['each']), ('total', r['total'])):
            if k in s and r['n'] > 1:
                out.append((s['role'], k, s[k], round(got, 3), abs(s[k] - got) < .012))
        m, n = (max(q['move'].values(), key=lambda q: q['dur']) for q in (s, r))
        swap = other and s['role'] != 'bar'
        want, e = m['dur'] * (new['seconds'] / home['seconds'] if swap else 1), new['ease'] if swap else m['ease']
        if not swap:
            of = lambda q, unit: np.ravel(np.asarray(q['px'] if unit == 'px' else q['own'] if q.get('own') is not None else q.get('v', 0), float))[:4]
            a, b = ({k: of(v, s['move'].get(k, v).get('unit')) for k, v in q['move'].items()} for q in (s, r))
            out.append((s['role'], 'path', sorted(a), sorted(b), set(a) == set(b) and all(k in ('shape', 'clip') or a[k].shape == b[k].shape and np.abs(a[k] - b[k]).max() < .06 * max(1, np.abs(a[k]).max()) for k in a)))
        out.append((s['role'], 'seconds', round(want, 2), round(n['dur'], 2), abs(want - n['dur']) < .06 * want + .02))
        slack = .5 * dt / n['dur']                                     # a start between two frames is not known better
        off = min(float(np.abs(np.asarray(curve(e)(np.clip(p + d, 0, 1))) - np.asarray(curve(n['ease'])(p))).max()) for d in np.linspace(-slack, slack, 9))
        out.append((s['role'], 'curve', e, n['ease'], off < .05))
    return out


def say(S):
    """The score in words."""
    out = []
    for s in S:
        n = f" ({s['pieces']} pieces, {'%.2f s apart' % s['step'] if 'step' in s else 'over %.2f s' % s['total']})" if s['pieces'] > 1 else ''
        w = s.get('wait', 0)
        out.append(s['role'] + n + ': ' + (f"{w:.2f} s after the page opens" if 'after' not in s else f"carries on where the {s['after']} stops" if s['mark'] == 'next' else
                   f"when the {s['after']} is {s['done']:.0%} there" if s['mark'] == 'under way' else f"together with the {'last piece of the ' if s['mark'] == 'last begins' else ''}{s['after']}" if 'begins' in s['mark'] and not w else
                   f"{w:+.2f} s from when the {s['after']} {s['mark']}") + f"  [{s['sure']}]")
    return out
