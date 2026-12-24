"""Parts of a page that sit in a shadow DOM (custom elements, embedded apps): document.querySelector does not find them."""
import json
import re

import cv2
import numpy as np

from test_web_canvas import _record

# A closed box with a scene in a canvas, a box moved by its own style sheet, one moved by a script, words beside no element
# at all, a box in a box, and page text shown through a slot. The page's own `b` rule must not reach inside, nor theirs outside.
PAGE = '''<!doctype html><html><head><style>b{display:block;background:#f00;width:300px;height:20px}body{margin:0;background:#fff;font:20px sans-serif}</style></head>
<body><div id=app style="height:200px"></div><x-card id=card><b id=light style="width:60px">in</b></x-card><x-time id=time>fallback</x-time><b>out</b><script>
const root=app.attachShadow({mode:'closed'});root.innerHTML='<style>canvas{display:block}</style><canvas width=400 height=200></canvas>';
const g=root.querySelector('canvas').getContext('webgl');(function draw(){const s=performance.now()/1000;requestAnimationFrame(draw);g.disable(g.SCISSOR_TEST);g.clearColor(0,0,.2,1);g.clear(g.COLOR_BUFFER_BIT);
g.enable(g.SCISSOR_TEST);g.scissor(20+200*s,50,60,100);g.clearColor(1,.6,0,1);g.clear(g.COLOR_BUFFER_BIT)})();
const c=card.attachShadow({mode:'open'});c.innerHTML='<style>@keyframes go{to{transform:translateX(300px)}}b{display:block;width:50px;height:50px;background:#08f}#css{animation:go 1s linear both}</style><b id=css></b><b id=js></b><div id=in></div><slot></slot>';
const sheet=new CSSStyleSheet();sheet.replaceSync(':host{display:block;background:#dfd}#js{background:#0a0}');c.adoptedStyleSheets=[sheet];
const deep=c.getElementById('in').attachShadow({mode:'closed'});deep.innerHTML='<p style="margin:0;height:30px;width:30px;background:#808"></p>';
const t=time.attachShadow({mode:'open'});
(function move(){const s=performance.now()/1000;requestAnimationFrame(move);c.getElementById('js').style.transform=`translateX(${200*s}px)`;deep.firstChild.style.width=30+300*s+'px';t.textContent=s<.5?'this minute':'2 minutes ago';
if(s>.7&&!c.getElementById('new')){const n=document.createElement('b');n.id='new';c.append(n)}})()</script></body></html>'''


def test_what_sits_in_a_shadow_dom_is_copied(tmp_path):
    r = _record(tmp_path, PAGE, 1.2)
    assert not r['uncopied'] and r['checked'] == 100 and len(r['canvas']) == 1 and r['canvas'][0]['off_worst'] < 1, r
    assert r['off_worst'] < .05 and not r['astray'], (r['off'], r['astray'])
    a, b = (cv2.imread(str(tmp_path / 'out' / 'original' / 'frames' / f'{i:06d}.png')) for i in (3, 30))
    assert np.abs(a.astype(int) - b)[:200].mean() > 5 and np.abs(a.astype(int) - b)[200:350].mean() > 5      # the page itself moved
    page = (tmp_path / 'out' / 'page.html').read_text(encoding='utf-8')
    assert page.count('<script') == 1 and 'attachShadow({mode' not in page.split('<script')[0]
    M = json.loads((tmp_path / 'out' / 'motion.json').read_text(encoding='utf-8'))
    from motiontrack.web import recipe
    ids = {c['id'] for c in M['ch']}
    assert set(recipe.facts(tmp_path / 'out' / 'original' / 'still.html', ids)) == ids                        # the tools for other pages find them too
    css = [c for c in M['ch'] if c['p'] == 'transform']
    assert len(css) == 2 and all(len(c['s']) == 1 and c['s'][0][4] == 'none' for c in css), css
    assert max(abs(c['s'][0][0]) for c in css) < 3 and min(abs(c['s'][0][1] - 1000) for c in css) < 3        # on the frame clock


def test_a_shadow_dom_inside_html_that_cannot_be_written_down(tmp_path):
    """A <div> inside a <p> splits it when it is read again, so its children travel as data, and what is in them with them."""
    page = '''<!doctype html><body style="margin:0"><p id=p style="margin:0"></p><script>const d=document.createElement('div');p.append(d);const r=d.attachShadow({mode:'closed'});
r.innerHTML='<i style="display:block;width:100px;height:100px;background:#c00"></i>';(function f(){requestAnimationFrame(f);r.firstChild.style.transform=`translateX(${performance.now()/3}px)`})()</script></body>'''
    r = _record(tmp_path, page, .8)
    assert 'data-kids' in re.sub(r'<script.*', '', (tmp_path / 'out' / 'page.html').read_text(encoding='utf-8'), flags=re.S)
    assert r['off_worst'] < .05, r['off']
    assert (cv2.imread(str(tmp_path / 'out' / 'ours' / 'frames' / '000012.png'))[50] == [0, 0, 204]).all(1).sum() >= 99
