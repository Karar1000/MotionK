"""What waits for what: asked on a page whose answers are known, written as a score and read back from a page with other text."""
import json
from pathlib import Path

import pytest

pytest.importorskip('playwright')

from motiontrack.web import causes  # noqa: E402
from motiontrack.web.recorder import record_page  # noqa: E402
from motiontrack.web.transfer import script  # noqa: E402

RISE = dict(y=dict(unit='%', own=(1.0, 0.0), px=(80, 0), dur=.8, ease='expo.out'))
SCORE = [dict(role='headline', part=0, pieces=3, sure='asked', wait=.2, step=.12, move=RISE),
         dict(role='intro text', part=1, pieces=2, sure='asked', after='headline', mark='next', step=.12, move=RISE),
         dict(role='navigation', part=2, pieces=3, sure='asked', after='headline', mark='ends', wait=.1, step=.05, move=dict(opacity=dict(v=(0.0, 1.0), dur=.5, ease='power1.out')))]
ROLES = dict(title='h1', lead=['.lead'], nav=['nav a'])
PAGE = """<!DOCTYPE html><meta charset=utf-8><style>body{margin:0;font:20px sans-serif}header{position:fixed;inset:0 0 auto}nav{display:flex;gap:20px}h1{font-size:80px;line-height:1;margin:90px 0 20px;width:700px}.lead{width:420px;line-height:1.3}</style>
<header><nav><a>Work</a><a>Studio</a><a>News</a></nav></header><h1>%s</h1><p class=lead>%s</p><script>%s</script>"""
KNOWN = """<!DOCTYPE html><meta charset=utf-8><style>body{margin:0;font:20px sans-serif}h1{font-size:70px}h1 span{display:inline-block}</style>
<h1>One two three</h1><p class=clock>On the clock, by itself</p><p class=after>Waits for the headline to be done</p><script>
const h = document.querySelector('h1'); h.innerHTML = h.textContent.split(' ').map(w => `<span>${w}</span>`).join(' ');
const up = (e, d) => e.animate([{ transform: 'translateY(60px)', opacity: 0 }, { transform: 'none', opacity: 1 }], { duration: 500, delay: d, easing: 'ease-out', fill: 'both' });
const all = [...h.children].map((e, k) => up(e, 200 + k * 100)); const later = document.querySelector('.after'); later.style.opacity = 0;
up(document.querySelector('.clock'), 950); Promise.all(all.map(a => a.finished)).then(() => { later.style.opacity = ''; up(later, 0); });
</script>"""


def _ask(folder, html, seconds):
    folder.mkdir()
    page = folder / 'page.html'
    page.write_text(html, encoding='utf-8')
    record_page(page.as_uri(), str(folder / 'first'), fps=30, frame_count=2, viewport=(1440, 900), collect_hints=False, watch=True, pictures=False)
    got = causes.ask(str(folder / 'first'), str(folder), seconds)
    assert not list(folder.glob('page.ask*.html'))
    return got


def test_the_page_says_what_waits_and_what_only_meets_by_chance(tmp_path):
    A = _ask(tmp_path / 'known', KNOWN, 3)
    R, C = A[0][2], {A[0][2][c['part']]['text'][:7]: c for c in causes.read(A)}
    assert C['On the ']['after'] is None and C['On the ']['sure'] == 'asked'
    c = C['Waits f']
    assert R[c['after']]['text'].startswith('One') and c['mark'] == 'ends' and c['sure'] == 'asked'


@pytest.mark.parametrize('title, lead', [('A chair', 'Two sides and a seat.'), ('From a split log to a chair you sink into', 'Two bent sides, a handful of rails and a woven seat. This is how the parts come together at last.')])
def test_a_score_holds_on_other_text_and_with_another_feel(tmp_path, title, lead):
    other = dict(seconds=1.2, ease='power3.out')
    A = _ask(tmp_path / 'ours', PAGE % (title, lead, script(causes.cast(SCORE, ROLES, other), 'a test')), 5)
    rows = causes.compare(SCORE, A, other)
    assert len(rows) >= 9 and all(r[-1] for r in rows), rows


def test_the_check_notices_a_score_that_was_lost(tmp_path):
    T = causes.cast(SCORE, ROLES)
    for r in T:
        for k in ('after', 'mark', 'step'):
            r.pop(k, None)
        r['wait'] = .2
    rows = causes.compare(SCORE, _ask(tmp_path / 'lost', PAGE % ('From a split log to a chair you sink into', 'Two bent sides, a handful of rails and a woven seat.', script(T, 'a test')), 3))
    assert {r[0] for r in rows if not r[-1]} >= {'headline', 'intro text', 'navigation'}


def test_end_signals_arrive_on_the_recorded_clock(tmp_path):
    page = tmp_path / 'ends.html'
    page.write_text("""<!DOCTYPE html><style>div{width:50px;height:50px;background:red}</style><div id=a></div><div id=b style="opacity:0"></div><script>
    const go = (e, d) => e.animate([{ opacity: 0 }, { opacity: 1 }], { duration: d, fill: 'both' });
    go(a, 500).finished.then(() => go(b, 300));</script>""", encoding='utf-8')
    record_page(page.as_uri(), str(tmp_path / 'r'), fps=30, frame_count=45, viewport=(800, 600), collect_hints=False, watch=True, pictures=False)
    R, _ = causes.opening(str(tmp_path / 'r'), (800, 600))
    assert [round(r['delay'], 1) for r in R] == [0.0, 0.5]


def test_a_swapped_manner_keeps_the_links_and_can_be_seen(tmp_path):
    wipe = dict(clip=dict(v=([0.0, 0.0, 100.0, 0.0], [0.0, 0.0, -20.0, 0.0]), dur=.9, ease='circ.out'))
    new = causes.swap(SCORE, dict(headline=dict(move=wipe, unit='words', pieces=3, step=0.0)))
    assert [(s['role'], s.get('after')) for s in new] == [(s['role'], s.get('after')) for s in SCORE]
    assert min(causes.apart(SCORE, new).values()) == 1.0
    nearly = [dict(s, move={k: dict(m, dur=m['dur'] * 1.05) for k, m in s['move'].items()}) for s in SCORE]
    assert max(causes.apart(SCORE, nearly).values()) < .1
    page = PAGE % ('From a split log to a chair you sink into', 'Two bent sides, a handful of rails and a woven seat.', script(causes.cast(new, ROLES), 'a test'))
    rows = causes.compare(new, _ask(tmp_path / 'swapped', page, 4))
    assert len(rows) >= 9 and all(r[-1] for r in rows), rows
