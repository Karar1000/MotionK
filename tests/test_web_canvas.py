"""A WebGL canvas moved again without the page's scripts: the page here is ours, so we know what should come out."""
import json
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

from motiontrack.studio import site
from motiontrack.web import glmotion, replica

PAGE = '''<!doctype html><html><body style="margin:0;background:#000;height:1600px"><canvas id=c width=400 height=300></canvas>
<canvas id=d width=200 height=300></canvas><script>
const start=(c,late)=>{const g=c.getContext('webgl'),sh=(t,s)=>{const o=g.createShader(t);g.shaderSource(o,s);g.compileShader(o);g.attachShader(p,o)},p=g.createProgram();
sh(g.VERTEX_SHADER,'attribute vec2 a;attribute float b;uniform float uTurn;uniform vec2 uGrow[2];varying float v;void main(){float s=sin(uTurn),c=cos(uTurn);v=b;gl_Position=vec4(mat2(c,s,-s,c)*a*uGrow[1].x+vec2(0.,b*.2),0.,1.);gl_PointSize=9.;}');
sh(g.FRAGMENT_SHADER,'precision mediump float;uniform sampler2D t;varying float v;uniform vec4 uTint;void main(){gl_FragColor=texture2D(t,gl_PointCoord)*uTint*(.5+v*.5);}');
g.linkProgram(p);g.useProgram(p);const u=n=>g.getUniformLocation(p,n),pts=new Float32Array(120);for(let i=0;i<40;i++){pts[3*i]=Math.cos(i*.7)*(.2+i*.015);pts[3*i+1]=Math.sin(i*.7)*(.2+i*.015);pts[3*i+2]=i%2}
g.bindBuffer(g.ARRAY_BUFFER,g.createBuffer());g.bufferData(g.ARRAY_BUFFER,pts,g.DYNAMIC_DRAW);
for(const [n,k,o] of [['a',2,0],['b',1,8]]){const l=g.getAttribLocation(p,n);g.enableVertexAttribArray(l);g.vertexAttribPointer(l,k,g.FLOAT,false,12,o)}
const pic=document.createElement('canvas');pic.width=pic.height=8;const x=pic.getContext('2d');x.fillStyle='#fff';x.fillRect(0,0,8,8);x.fillStyle='#f40';x.fillRect(2,2,4,4);
g.bindTexture(g.TEXTURE_2D,g.createTexture());g.texImage2D(g.TEXTURE_2D,0,g.RGBA,g.RGBA,g.UNSIGNED_BYTE,pic);g.texParameteri(g.TEXTURE_2D,g.TEXTURE_MIN_FILTER,g.NEAREST);
const [turn,grow,tint]=['uTurn','uGrow[0]','uTint'].map(u);
const draw=()=>{const s=performance.now()/1000;requestAnimationFrame(draw);const e=1-(1-Math.min(1,Math.max(0,(s-.2)/.8)))**3;
g.clearColor(0,0,.1,1);g.clear(g.COLOR_BUFFER_BIT);g.uniform1f(turn,s*1.5);g.uniform2fv(grow,[0,0,.3+.7*e,0]);g.uniform4f(tint,1,1,1,1);
if(late){pts[1]=Math.sin(s*3);g.bufferSubData(g.ARRAY_BUFFER,0,pts)} g.drawArrays(g.POINTS,0,40);
if(s>1){g.uniform4f(tint,0,1,0,1);g.uniform1f(turn,-s);g.drawArrays(g.POINTS,0,20)}};draw()};
start(c,false);setTimeout(()=>0);requestAnimationFrame(()=>start(d,true));</script></body></html>'''


def _record(tmp_path, page, seconds):
    pytest.importorskip('playwright')
    (tmp_path / 'www').mkdir()
    (tmp_path / 'www' / 'index.html').write_text(page, encoding='utf-8')
    quiet = type('Q', (SimpleHTTPRequestHandler,), dict(log_message=lambda *a: None))
    srv = ThreadingHTTPServer(('127.0.0.1', 0), partial(quiet, directory=str(tmp_path / 'www')))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        return replica.recreate(f'http://127.0.0.1:{srv.server_address[1]}/', str(tmp_path / 'out'), seconds, 0, 30, (800, 600))
    finally:
        srv.shutdown()


def test_a_canvas_moves_without_the_pages_scripts(tmp_path):
    r = _record(tmp_path, PAGE, 1.6)
    page = (tmp_path / 'out' / 'page.html').read_text(encoding='utf-8')
    assert page.count('<script') == 1 and 'performance.now()/1000' not in page
    assert r['checked'] == 100 and not r['uncopied'] and len(r['canvas']) == 2
    for c in r['canvas']:                                          # one with a second drawing halfway, one that rewrites its points
        assert c['points'] == 40 and c['off_worst'] < 1.0, c['off']
    M = json.loads((tmp_path / 'out' / 'motion.json').read_text(encoding='utf-8'))
    ch = {c['p']: c for c in M['gl']['canvases'][0]['ch']}
    turn, grow = ch['gl|--uTurn'], ch['gl|--uGrow']
    assert len(turn['s']) == 1 and turn['s'][0][4] == 'none'       # one straight line, not cut where the second drawing starts
    assert len(grow['s']) == 1 and grow['s'][0][4] == 'power2.out'
    assert abs(grow['s'][0][0] - 200) < 5 and abs(grow['s'][0][1] - 1000) < 5
    what = [m['what'] for m in site.moves(M)]
    assert 'uGrow 0.3 → 1' in what


def test_what_cannot_be_copied_is_said_and_not_scored(tmp_path):
    odd = PAGE.replace('g.drawArrays(g.POINTS,0,40);', 'g.drawArrays(g.POINTS,0,40);if(s>.3)g.texImage2D(g.TEXTURE_2D,0,g.RGBA,g.RGBA,g.UNSIGNED_SHORT_4_4_4_4,pic);')
    r = _record(tmp_path, odd, 0.8)
    assert len(r['uncopied']) == 2 and 'texture' in r['uncopied'][0][1]
    assert not r['canvas'] and r['checked'] < 90


def test_frames_with_the_same_commands_become_one_list():
    f = lambda v, n: [['uniform1f', None, 0, [{'o': 1}, v]], ['drawArrays', None, 0, [0, 0, n]]]
    c = dict(id=3, kind='webgl', attrs={}, size=[1, 1], names={'1': 'uA'}, frames=[f(0, 5)] + [f(k / 10, 5 + k % 2) for k in range(10)])
    g = glmotion.fit_canvas(c, 13, 100.0)
    assert len(g['segs']) == 2 and g['drawn'] == [0, 0] + [1] * 11      # two frames before the canvas existed
    assert g['segs'][-1]['ops'][1][3][2]['k'][-2:] == [5, 6] and len(g['ch']) == 1
