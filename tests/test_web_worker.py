"""A canvas that a page hands to a worker: drawn there, out of the page's sight, and on a clock of its own."""
import json

import cv2
import numpy as np
import pytest

from test_web_canvas import _record

# a bar that runs at 200 px/s, a flash from a timer at 500 ms, and what a script next to it says about its colour
DRAW = '''let g;const draw=()=>{const s=performance.now()/1000;requestAnimationFrame(draw);g.disable(g.SCISSOR_TEST);g.clearColor(0,0,self.flash?.6:.2,1);g.clear(g.COLOR_BUFFER_BIT);
g.enable(g.SCISSOR_TEST);g.scissor(20+200*s,50,60,100);g.clearColor(...COLOUR,1);g.clear(g.COLOR_BUFFER_BIT)};
onmessage=e=>{if(e.data.size)return;g=e.data.deep.canvas.getContext('webgl2');setTimeout(()=>{self.flash=true},500);draw();postMessage({hello:Object.keys(e.data).join()})}'''
PAGE = '''<!doctype html><body style="margin:0;background:#fff"><canvas id=c width=400 height=200 style="display:block"></canvas><canvas id=d width=300 height=100></canvas><p id=p>-</p><script>
const o=c.transferControlToOffscreen(),w=/*NEW*/;w.onmessage=e=>{p.textContent=e.data.hello};w.postMessage({size:1});w.postMessage({deep:{canvas:o},more:2},[o]);
const x=d.getContext('2d');(function f(){requestAnimationFrame(f);x.clearRect(0,0,300,100);x.fillStyle='#080';x.fillRect(performance.now()/5,10,40,40);/*MORE*/})()</script></body>'''
FILES = {'w.js': ("importScripts('colour.js');" + DRAW).encode(), 'colour.js': b'self.COLOUR=[1,.6,0]', 'm.js': ("import {COLOUR} from './mod.js';" + DRAW).encode(), 'mod.js': b'export const COLOUR=[1,.6,0]'}
BLOB = "new Worker(URL.createObjectURL(new Blob([" + json.dumps('const COLOUR=[1,.6,0];' + DRAW) + "])))"


def _bar(tmp_path, which, i):
    f = cv2.imread(str(tmp_path / 'out' / which / 'frames' / f'{i:06d}.png'))[100].astype(int)
    x = np.nonzero((f[:400, 2] > 200) & (f[:400, 0] < 50))[0]
    return (int(x[0]), len(x)) if len(x) else None


@pytest.mark.parametrize('new', ["new Worker('w.js')", "new Worker('m.js?v=1',{type:'module'})", BLOB])
def test_a_scene_drawn_by_a_worker_is_copied(tmp_path, new):
    r = _record(tmp_path, PAGE.replace('/*NEW*/', new), 1.2, FILES)
    assert not r['uncopied'] and r['checked'] == 100 and len(r['canvas']) == 2, (r['uncopied'], r['checked'])
    assert max(c['off_worst'] for c in r['canvas']) < 1 and r['off_worst'] < .1, (r['canvas'], r['off'])
    for i in range(1, 36):                                          # on the frame clock, not on its own
        assert all(abs(_bar(tmp_path, w, i)[0] - (20 + 200 * i / 30)) <= 1 for w in ('original', 'ours')), i
    blue = [cv2.imread(str(tmp_path / 'out' / 'ours' / 'frames' / f'{i:06d}.png'))[5, 5, 0] for i in (14, 16)]
    assert blue[0] < 60 and blue[1] > 140
    assert 'deep,more' in (tmp_path / 'out' / 'page.html').read_text(encoding='utf-8')       # the page heard from its worker, and only from it


def test_a_canvas_handed_over_but_drawn_by_the_page_itself(tmp_path):
    """Some libraries do that. One is emptied after every picture (WebGL), one keeps what was drawn (2D)."""
    page = '''<!doctype html><body style="margin:0"><canvas id=c width=400 height=200 style="display:block"></canvas><canvas id=d width=400 height=100></canvas><script>
const g=c.transferControlToOffscreen().getContext('webgl'),x=d.transferControlToOffscreen().getContext('2d');g.enable(g.SCISSOR_TEST);x.fillStyle='#00f';
(function f(){requestAnimationFrame(f);const s=performance.now()/1000;g.scissor(20+200*s,50,60,100);g.clearColor(1,.6,0,1);g.clear(g.COLOR_BUFFER_BIT);x.fillRect(200*s,10,3,60)})()</script></body>'''
    r = _record(tmp_path, page, 1)
    assert not r['uncopied'] and r['checked'] == 100 and len(r['canvas']) == 2 and max(c['off_worst'] for c in r['canvas']) < 1, (r['uncopied'], r['canvas'])
    for which in ('original', 'ours'):
        f = cv2.imread(str(tmp_path / 'out' / which / 'frames' / '000024.png')).astype(int)
        assert _bar(tmp_path, which, 24)[1] == 60 and ((f[230, :, 0] > 200) & (f[230, :, 1] < 50)).sum() > 50, which           # all its strokes, not only the last


def test_a_worker_that_is_ended_and_its_canvas_removed(tmp_path):
    """Loading screens do this: what it drew must be read before it is gone."""
    page = PAGE.replace('/*NEW*/', "new Worker('w.js')").replace('/*MORE*/', "if(performance.now()>600&&c.isConnected){w.terminate();c.remove()}")
    r = _record(tmp_path, page, 1.2, FILES)
    assert not r['uncopied'] and r['off_worst'] < .1, (r['uncopied'], r['off'])
    assert _bar(tmp_path, 'ours', 12) and not _bar(tmp_path, 'ours', 24)


def test_a_canvas_we_cannot_follow_is_said(tmp_path):
    """Handed over on a line of its own; and one that shows pictures made elsewhere."""
    new = "(()=>{const w=new Worker('w.js'),l=new MessageChannel();return{set onmessage(f){},postMessage(d,t){t?w.postMessage({size:1,p:l.port2},[l.port2]):0;if(t)l.port1.postMessage(d,t)}}})()"
    page = PAGE.replace('/*NEW*/', new).replace("const x=d.getContext('2d');", "const b=d.getContext('bitmaprenderer'),k=new OffscreenCanvas(300,100),x=k.getContext('2d');").replace('/*MORE*/', 'b.transferFromImageBitmap(k.transferToImageBitmap());')
    r = _record(tmp_path, page, .6, FILES)
    assert len(r['uncopied']) == 2 and any('worker' in why for _, why in r['uncopied']) and any('bitmaprenderer' in why for _, why in r['uncopied']), r['uncopied']
    assert r['checked'] < 85 and [m[1] for m in r['missing']] == [17, 6], r['missing']          # % of the picture
