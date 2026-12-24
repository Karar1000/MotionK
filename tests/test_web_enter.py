"""Sites that stand still behind a button until somebody comes in: the recording has to press it, and only that."""
import json

import cv2
import numpy as np
import pytest

from motiontrack.studio import site
from test_web_canvas import _record

# A loading screen that is ready after 0.3 s. Behind it a page with a menu and, once entered, a bar that runs at 300 px/s.
PAGE = '''<!doctype html><style>body{margin:0;overflow:hidden;font:20px sans-serif;background:#fff}#gate{position:fixed;inset:0;background:#123;color:#fff}#gate>*{position:absolute;left:300px;cursor:pointer}
#bar{width:50px;height:100px;background:#f60;margin-top:200px}#gate p{cursor:auto;top:20px}</style>
<nav><a href="/other">Work</a> <button>Explore</button></nav><div id=bar></div><div id=gate><p>/*WORDS*/</p></div><script>
let t0=null;const pressed=[],add=(s,y)=>{const b=document.createElement('button');b.textContent=s;b.style.top=y+'px';b.onclick=()=>{pressed.push(s);document.title=pressed.join();gate.style.transition='opacity .2s';gate.style.opacity=0;gate.style.pointerEvents='none';t0=performance.now()};gate.append(b)};
setTimeout(()=>{/*BUTTONS*/},300);(function f(){requestAnimationFrame(f);if(t0!==null)bar.style.transform=`translateX(${.3*(performance.now()-t0)}px)`})()</script>'''


def _gate(words='A short film', *buttons):
    return PAGE.replace('/*WORDS*/', words).replace('/*BUTTONS*/', ';'.join(f'add({json.dumps(b)},{200 + 60 * k})' for k, b in enumerate(buttons)))


def _title(tmp_path):
    h = (tmp_path / 'out' / 'original' / 'still.html').read_text(encoding='utf-8')
    return h.split('<title', 1)[1].split('>', 1)[1].split('<', 1)[0] if '<title' in h else ''


def test_it_goes_in_without_sound_and_records_on(tmp_path):
    r = _record(tmp_path, _gate('A short film', 'Enter Enter', 'ENTER WITHOUT AUDIO'), 1.2)
    assert _title(tmp_path) == 'ENTER WITHOUT AUDIO' and r['entered']['text'] == 'ENTER WITHOUT AUDIO', r['entered']
    at = r['entered']['frame']
    assert 9 <= at <= 30 and r['frames'] == at + 36                          # the asked time starts once we are in
    assert r['checked'] == 100 and r['off_worst'] < .1, r['off']
    f = cv2.imread(str(tmp_path / 'out' / 'ours' / 'frames' / f"{r['frames'] - 1:06d}.png"))[250].astype(int)
    assert np.nonzero((f[:, 2] > 200) & (f[:, 0] < 50))[0].min() > 250       # and there the page moves
    ev = [json.loads(l) for l in (tmp_path / 'out' / 'original' / 'inputs.jsonl').read_text(encoding='utf-8').splitlines()]
    assert [e['type'] for e in ev if e['type'].startswith('pointer') and e['type'] != 'pointermove'] == ['pointerdown', 'pointerup']


@pytest.mark.parametrize('words,button', [('Are you over 18 years old?', 'Enter'), ('We use cookies', 'Continue'), ('By entering you accept our terms', 'Enter site')])
def test_a_question_for_a_person_is_left_to_a_person(tmp_path, words, button):
    r = _record(tmp_path, _gate(words, button), .9)
    assert _title(tmp_path) == '' and r['entered'] is None and r['frames'] == 27 and r['waits'] == button, (r['entered'], r['waits'])


def test_buttons_of_an_open_page_are_left_alone(tmp_path):
    """'Explore' and 'Start' stand on many pages, and a link leads somewhere else."""
    page = '''<!doctype html><body style="margin:0;height:3000px"><a href="/x">Enter</a><button onclick="document.title='no'">Explore</button><form><button>Enter</button></form><p>Words</p>'''
    r = _record(tmp_path, page, .9)
    assert _title(tmp_path) == '' and r['entered'] is None and r['waits'] is None and r['frames'] == 27


def test_the_report_says_it():
    take = dict(checked=100.0, off_median=0.0, off_worst=0.0, worst_frame=0, astray=[], travelled=900, asked_scroll=900, names={}, groups=[], moves=[], clean=0)
    assert any('Enter site' in c and 'waits' in c for c in site.verdict(dict(take, waits='Enter site'))['check'])
    assert any("'Enter'" in c for c in site.verdict(dict(take, entered=dict(text='Enter', frame=30), fps=30))['check'])
