"""Motion from one page to another: what starts a move, the recipe, and the recipe measured back on the new page."""
import json
import os
import sys

import numpy as np
import pytest

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from motiontrack.web.recipe import facts, rules, settle
from motiontrack.web.recorder import record_page
from motiontrack.web.replica import scroll_inputs
from motiontrack.web.stages import find_stages, find_zones
from motiontrack.web import transfer
from motiontrack.web.transfer import differences, plan, roles, script
from motiontrack.web.triggers import Take, _padded, find

CSS = '<style>*{margin:0;box-sizing:border-box}body{font:20px/1.2 sans-serif;padding:0 40px}h1{font-size:%dpx;padding-top:120px}.pic{height:400px;margin-top:80px;overflow:hidden}' \
      '.pic img{width:100%%;height:100%%;display:block;background:#567}p{font-size:32px;margin-top:300px}.end{height:1600px}</style>'
# the known motion: headline words over 0.4 s in total, a paragraph that starts when it enters the screen, a drifting picture
MOTION = [
    {'what': 'h1', 'on': 'load', 'split': 'words', 'total': .4, 'parts': {'y': {'from': {'y': '110%'}, 'to': {'y': '0%'}, 'seconds': 1.0, 'ease': 'power3.out'}}},
    {'what': 'p', 'on': 'view', 'at': 1, 'split': 'words', 'total': .4, 'parts': {'y': {'from': {'y': '110%'}, 'to': {'y': '0%'}, 'seconds': 1.0, 'ease': 'power3.out'}}},
    {'what': '.pic > img', 'on': 'crossing the screen', 'from': -10, 'to': 10, 'scale': 1.2}]


def _page(path, size, title, text, motion):
    path.write_text('<!doctype html><html><head>' + CSS % size + f'</head><body><h1>{title}</h1><div class="pic"><img alt="" src="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22/>">'
                    f'</div><p>{text}</p><div class="end"></div>' + (f'<script>{motion}</script>' if motion else '') + '</body></html>', encoding='utf-8')


def _measure(page, tmp):
    takes = []
    for n, (sec, start) in enumerate(((3.4, 1.7), (5.4, 2.3))):
        out = str(tmp / f'{page.stem}{n}')
        record_page(page.as_uri(), out, fps=30, frame_count=int(sec * 30), viewport=(1000, 700), collect_hints=False, watch=True, inputs=scroll_inputs(sec, 30, 900, start, (1000, 700)))
        takes.append((out, Take(out)))
    A, B = takes[0][1], takes[1][1]
    M = find(A, B)
    return settle(rules(A, M, facts(os.path.join(takes[0][0], 'still.html'), {m['id'] for m in M}, (1000, 700))))


def test_recipe_survives_a_move_to_another_page(tmp_path):
    a, b = tmp_path / 'a.html', tmp_path / 'b.html'
    _page(a, 90, 'One two three four', 'This paragraph has nine words in it, all moving.', script(MOTION, 'a test'))
    first = _measure(a, tmp_path)
    _page(b, 60, 'A headline with clearly more words in it', 'Only five words this time.', '')
    T, _ = plan(first, roles(b, (1000, 700)))
    _page(b, 60, 'A headline with clearly more words in it', 'Only five words this time.', script(T, 'a'))
    for R, words in ((first, (4, 9)), (_measure(b, tmp_path), (8, 5))):
        title, text, pic = (next(r for r in R if r['trigger'] == t) for t in ('load', 'view', 'scroll'))
        assert (title['n'], text['n']) == words
        for r in (title, text):
            m = r['move']['y']
            assert m['ease'] == 'power3.out' and abs(m['dur'] - 1) < .04 and m['unit'] == '%' and abs(m['own'][0] - 1.1) < .02
            assert abs(r['stagger']['total'] - .4) < .04                     # the total stays, whatever the number of words
        assert .95 < text['at'] < 1.08
        assert np.allclose(pic['cross'], [-10, 10], atol=.8)


STAGE = """<!doctype html><style>*{margin:0;box-sizing:border-box}body{font:20px sans-serif;background:#eee;transition:background-color .4s}.top{height:560px}
.room{height:1050px}.held{position:sticky;top:0;height:700px;background:#345}.a{height:900px}.b{height:1500px}</style><body><div class="top"></div><div class="room"><div class="held"></div></div>
<div class="a"></div><div class="b"></div><script>const h=document.querySelector('.held'),r=document.querySelector('.room'),b=document.querySelector('.b'),c=v=>Math.min(1,Math.max(0,v));
const f=()=>{const q=r.getBoundingClientRect(),g=Math.min(c((.6-q.top/700)/.6),c((q.bottom/700-.4)/.6));GROW;document.body.style.backgroundColor=-q.top/700>=.25&&b.getBoundingClientRect().top>350?'#263':'#eee'};addEventListener('scroll',f);f()</script>"""
# the same look built in two ways: a real change of size, and a clip
WAYS = {'size': "h.style.width=900+100*g+'px';h.style.marginLeft=50-50*g+'px';h.style.borderRadius=20-20*g+'px'", 'clip': "h.style.clipPath=`inset(0px ${50-50*g}px round ${20-20*g}px)`"}


@pytest.mark.parametrize('way', WAYS)
def test_held_and_growing_section(tmp_path, way):
    page = tmp_path / 'p.html'
    page.write_text(STAGE.replace('GROW', WAYS[way]), encoding='utf-8')
    T = []
    for n, (sec, start) in enumerate(((3.6, .5), (5.6, .9))):
        out = str(tmp_path / f'{n}')
        record_page(page.as_uri(), out, fps=30, frame_count=int(sec * 30), viewport=(1000, 700), collect_hints=False, watch=True, inputs=scroll_inputs(sec, 30, 2600, start, (1000, 700), glide=True))
        T.append(Take(out))
    (s,), (z,) = find_stages(*T), find_zones(*T, find_stages(*T))
    assert s['height'] == 1 and abs(s['pin'] - .5) < .02 and s['top'] == 0
    g = s['grow']
    assert np.allclose(g['inset'], [50, 0], atol=1) and np.allclose(g['corner'], [20, 0], atol=1)
    assert np.allclose(g['in'], [.6, 0], atol=.03) and np.allclose(g['out'], [1, .4], atol=.03)
    assert abs(z['held'] - .25) < .05 and abs(z['dur'] - .4) < .07


def test_short_clip_notation():
    forms = _padded('clip-path', ['inset(0px 40px round 30px)', 'inset(0px 20px round 15px)', 'inset(0px)', 'none'])
    assert [v for _, v in forms] == [[0, 40, 0, 40, 30], [0, 20, 0, 20, 15], [0] * 5, [0] * 5]


def test_one_command_does_it_all_and_checks_itself(tmp_path, monkeypatch):
    monkeypatch.setattr(transfer, 'PACES', ((3.4, 1.7), (5.4, 2.3)))
    a, b = tmp_path / 'a.html', tmp_path / 'b.html'
    _page(a, 90, 'One two three four', 'This paragraph has nine words in it, all moving.', script(MOTION, 'a test'))
    _page(b, 60, 'A headline with clearly more words in it', 'Only five words this time.', '')
    before = b.read_text(encoding='utf-8')
    r = transfer.carry(a.as_uri(), str(b), str(tmp_path / 'out'), 900, False, True, (1000, 700))
    assert r['rows'] == ['headline', 'running text', 'pictures drift'] and r['not_used'] == [] and r['differences'] == []
    assert 'const MOTION' in (tmp_path / 'out' / 'motion.js').read_text(encoding='utf-8') and b.read_text(encoding='utf-8') == before


def test_differences_are_the_ones_a_person_would_see():
    row = lambda **k: dict(dict(name='links', seconds=.5, ease='expo.out', shift='-100%'), **k)
    assert differences([row()], [row(seconds=.52, shift='-103%')]) == []
    assert differences([row()], [row(seconds=.6, ease='none')]) == [('links', 'seconds', .5, .6), ('links', 'ease', 'expo.out', 'none')]
    assert differences([row()], []) == [('links', 'whole row', 'there', 'missing')]
