"""Motion from one page to another: what starts a move, the recipe, and the recipe measured back on the new page."""
import json
import os
import sys

import numpy as np

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from motiontrack.web.recipe import facts, rules, settle
from motiontrack.web.recorder import record_page
from motiontrack.web.replica import scroll_inputs
from motiontrack.web.transfer import plan, roles, script
from motiontrack.web.triggers import Take, find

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
