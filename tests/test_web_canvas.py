"""A WebGL canvas moved again without the page's scripts: the page here is ours, so we know what should come out."""
import json
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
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


def test_every_point_has_its_own_path(tmp_path):
    from motiontrack.web import dots
    # a sphere of points that turns and grows, drawn straight from the front: x, y and z are known at any time
    ball = PAGE.replace('attribute vec2 a;attribute float b;', 'attribute vec3 a;').replace('varying float v;void main(){float s=sin(uTurn),c=cos(uTurn);v=b;', 'varying vec3 vColour;varying float vAlpha;void main(){float s=sin(uTurn),c=cos(uTurn);vec3 p = a;p.xz=mat2(c,-s,s,c)*p.xz;p*=uGrow[1].x;vColour=vec3(1.,.5,0.);vAlpha=1.;')
    ball = ball.replace('gl_Position=vec4(mat2(c,s,-s,c)*a*uGrow[1].x+vec2(0.,b*.2),0.,1.)', 'gl_Position = vec4(p.xy*vec2(.6,.8),0.,1.)')
    ball = ball.replace('varying float v;uniform vec4 uTint;', 'varying float vAlpha;uniform vec4 uTint;').replace('(.5+v*.5)', 'vAlpha')
    ball = ball.replace("[['a',2,0],['b',1,8]]", "[['a',3,0]]").replace('pts[3*i+2]=i%2', 'pts[3*i+2]=i/50')
    for page, space in ((PAGE, 'screen'), (ball, 'own')):
        d = tmp_path / space
        d.mkdir()
        _record(d, page, 1.4)
        D = dots.read(str(d / 'out' / 'page.html'))
        l = next(l for l in D['layers'] if l['canvas'] == min(x['canvas'] for x in D['layers']) and l['drawn'] == 40)
        assert l['space'] == space and not D['problems'] and l['P'].shape[1:] == (40, 3)
        i = np.arange(40)
        a = np.stack([np.cos(i * .7) * (.2 + i * .015), np.sin(i * .7) * (.2 + i * .015), i / 50 if space == 'own' else i % 2], 1)
        for k, f in enumerate(l['frames']):
            t = f / 30
            grow = .3 + .7 * (1 - (1 - np.clip((t - .2) / .8, 0, 1)) ** 3)
            c, s = np.cos(1.5 * t), np.sin(1.5 * t)
            if space == 'own':
                want = np.stack([c * a[:, 0] + s * a[:, 2], a[:, 1], -s * a[:, 0] + c * a[:, 2]], 1) * grow
                got = l['P'][k]
            else:
                x, y = (c * a[:, 0] - s * a[:, 1]) * grow, (s * a[:, 0] + c * a[:, 1]) * grow + a[:, 2] * .2
                want, got = np.stack([(x + 1) * 200, (1 - y) * 150], 1), l['screen'][k]
            assert np.abs(got - want).max() < (2e-3 if space == 'own' else .2), (space, f)
    assert abs(l['width'][0][0] - 9 / 120) < 1e-3 and np.allclose(l['colour'][0][0], [1, .5, 0])
    for ext in ('usda', 'npz') + (('usdc',) if dots.can_usdc() else ()):
        dots.write(D, str(tmp_path / f'dots.{ext}'))
    if dots.can_usdc():
        from pxr import Usd, UsdGeom
        for ext in ('usda', 'usdc'):
            st = Usd.Stage.Open(str(tmp_path / f'dots.{ext}'))
            n = D['layers'].index(l) + 1
            g = UsdGeom.Points.Get(st, f'/dots/layer_{n}')
            assert np.abs(np.array(g.GetPointsAttr().Get(20)) - l['P'][list(l['frames']).index(20)]).max() < 1e-5
            assert len(g.GetIdsAttr().Get()) == 40 and st.GetTimeCodesPerSecond() == 30


def test_a_position_that_does_not_match_the_picture_is_not_called_3d():
    from motiontrack.web import dots
    r = np.random.default_rng(0)
    X = r.uniform(-1, 1, (5, 50, 3))
    clip = np.concatenate([X[..., :2] * .5, np.zeros((5, 50, 1)), np.ones((5, 50, 1))], -1)
    assert abs(dots._own_space(clip, X, (400, 400)) - .01) < 1e-9
    turned = X.copy()
    turned[3:, :, 0] = X[3:, :, 2]                                 # the object turned after this position was taken
    assert dots._own_space(clip, turned, (400, 400)) is None
    assert dots._own_space(clip, X * [1, 1, 0], (400, 400)) is None
