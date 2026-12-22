"""A WebGL canvas moved again without the page's scripts: the page here is ours, so we know what should come out."""
import json
import shutil
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import cv2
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


def _record(tmp_path, page, seconds, files=None):
    pytest.importorskip('playwright')
    (tmp_path / 'www').mkdir()
    (tmp_path / 'www' / 'index.html').write_text(page, encoding='utf-8')
    for name, data in (files or {}).items():
        (tmp_path / 'www' / name).write_bytes(data)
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


# two pictures that take turns on the left, a video on the right, each as a texture that is given again in every frame
PICTURES = '''<!doctype html><html><body style="margin:0;background:#000;height:1600px"><canvas id=c width=400 height=300 style="display:block"></canvas><script>
const g=c.getContext('webgl'),p=g.createProgram(),sh=(t,s)=>{const o=g.createShader(t);g.shaderSource(o,s);g.compileShader(o);g.attachShader(p,o)};
sh(g.VERTEX_SHADER,'attribute vec2 a;uniform vec2 uAt;varying vec2 v;void main(){v=a;gl_Position=vec4(a*vec2(.8,1.6)+uAt,0.,1.);}');
sh(g.FRAGMENT_SHADER,'precision mediump float;uniform sampler2D t;varying vec2 v;void main(){gl_FragColor=texture2D(t,v);}');g.linkProgram(p);g.useProgram(p);
g.bindBuffer(g.ARRAY_BUFFER,g.createBuffer());g.bufferData(g.ARRAY_BUFFER,new Float32Array([0,0,1,0,0,1,1,1]),g.STATIC_DRAW);g.enableVertexAttribArray(0);g.vertexAttribPointer(0,2,g.FLOAT,false,0,0);
g.bindTexture(g.TEXTURE_2D,g.createTexture());for(const k of [g.TEXTURE_WRAP_S,g.TEXTURE_WRAP_T])g.texParameteri(g.TEXTURE_2D,k,g.CLAMP_TO_EDGE);g.texParameteri(g.TEXTURE_2D,g.TEXTURE_MIN_FILTER,g.LINEAR);g.pixelStorei(g.UNPACK_FLIP_Y_WEBGL,true);
const at=g.getUniformLocation(p,'uAt'),pics=['a.png','b.png'].map(s=>Object.assign(new Image(),{src:s})),film=Object.assign(document.createElement('video'),{muted:true,loop:true,src:'v.webm'});film.play();
const put=(x,s)=>{g.uniform2f(at,x,-.8);g.texImage2D(g.TEXTURE_2D,0,g.RGBA,g.RGBA,g.UNSIGNED_BYTE,s);g.drawArrays(g.TRIANGLE_STRIP,0,4)};
(function draw(){const s=performance.now()/1000;requestAnimationFrame(draw);g.clear(g.COLOR_BUFFER_BIT);put(-.9,pics[Math.floor(s*5)%2]);if(film.readyState>1)put(.1,film)})()</script></body></html>'''


def _picture(seed, w=160, h=120):
    r = np.random.default_rng(seed)
    return cv2.resize(r.integers(0, 256, (6, 8, 3), np.uint8), (w, h), interpolation=cv2.INTER_CUBIC)


def _film(path, n=20):
    v = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'VP80'), 10, (160, 120))
    if not v.isOpened():
        pytest.skip('this OpenCV cannot write a .webm')
    for k in range(n):
        v.write(np.roll(_picture(9), 8 * k, 1))
    v.release()
    return path.read_bytes()


def test_pictures_and_a_video_inside_a_scene(tmp_path):
    files = {k: cv2.imencode('.png', _picture(s))[1].tobytes() for k, s in (('a.png', 1), ('b.png', 2))}
    r = _record(tmp_path, PICTURES, 1.2, dict(files, **{'v.webm': _film(tmp_path / 'v.webm')}))
    assert not r['uncopied'] and r['canvas'][0]['off_worst'] < 1.5, r
    M = json.loads((tmp_path / 'out' / 'motion.json').read_text(encoding='utf-8'))
    kept = M['gl']['urls']
    assert sum(u.startswith('data:image/png') for u in kept) == 2                  # the files themselves, not their address
    assert sum(u.startswith('data:image/jpeg') for u in kept) > 1                  # frames of the video
    assert sum(len(b[1]) for b in M['gl']['blobs']) < 5000 and len(M['gl']['canvases'][0]['segs']) <= 3
    a = cv2.imread(str(tmp_path / 'out' / 'ours' / 'frames' / '000020.png'))[40:200, 25:375]
    assert a[:, :155].std() > 20 and a[:, 180:].std() > 20                         # really drawn, on both sides


def test_a_picture_that_was_redirected_is_kept_and_a_lost_one_is_said(tmp_path):
    """The recording still finds a picture by its address, so the score alone does not show that it is missing in the file."""
    e = lambda u, s, **r: dict(request=dict(url=u), response=dict(dict(status=s, content={}), **r))
    log = [e('https://a.example/pic?w=9', 302, redirectURL='/x/b.png'), e('https://a.example/x/b.png', 307, redirectURL='https://cdn.example/b.png'),
           e('https://cdn.example/b.png', 200, content=dict(text='QUJD', encoding='base64', mimeType='image/png')),
           e('https://a.example/round', 302, redirectURL='/round')]
    (tmp_path / 'capture.har').write_text(json.dumps(dict(log=dict(entries=log))), encoding='utf-8')
    use = lambda i: dict(frames=[[['texImage2D', None, 0, [3553, 0, 6408, 6408, 5121, {'u': i}]]]])
    G = dict(urls=['https://a.example/pic?w=9', 'https://a.example/round'], tex=[0, 1], canvases=[use(0), use(1)])
    glmotion._embed(tmp_path, G)
    assert G['urls'] == ['data:image/png;base64,QUJD', 'https://a.example/round']
    assert 'note' not in G['canvases'][0] and 'not in our copy' in G['canvases'][1]['note']


def test_words_that_appear_later_stay_on_one_line(tmp_path):
    page = '''<!doctype html><body style="margin:0;font:20px sans-serif"><h1 id=h style="width:600px"></h1><script>
const step=()=>{if(performance.now()<300)return requestAnimationFrame(step);h.innerHTML='Four words side by'.split(' ').map(w=>`<div style="display:inline-block;margin-right:9px">${w}</div>`).join('')};step()</script></body>'''
    r = _record(tmp_path, page, .8)
    assert r['off_worst'] < .05 and not r['astray'], (r['off'], r['astray'])


def test_shapes_that_slide_into_an_svg_are_painted(tmp_path):
    page = '''<!doctype html><style>body{margin:0;background:#f9a}#w{position:fixed;inset:0;overflow:hidden}svg{display:block;width:800px;height:280px;margin-top:10px}
path{translate:0 125%;transition:translate .5s ease-out}.on path{translate:0 0}</style><body><div id=w><svg viewBox="0 0 800 280"><g><path d="M20 10h200v250h-200z"/></g></svg>
<svg viewBox="0 0 800 280"><g><path style="transition-delay:.1s" d="M300 10h200v250h-200z"/></g></svg></div><script>
const step=()=>{if(performance.now()<200)return requestAnimationFrame(step);w.classList.add('on')};step()</script></body>'''
    r = _record(tmp_path, page, 1.1)
    assert r['off_worst'] < .5, r['off']


def test_a_video_stands_still_when_there_is_too_much_of_it(tmp_path, monkeypatch):
    from motiontrack.web import recorder
    js = tmp_path / 'js'
    shutil.copytree(recorder.HERE, js, ignore=shutil.ignore_patterns('*.py', '__pycache__'))
    w = js / 'glwatch.js'
    w.write_text(w.read_text(encoding='utf-8').replace('film: 40e6', 'film: 1'), encoding='utf-8')
    monkeypatch.setattr(recorder, 'HERE', str(js))
    r = _record(tmp_path, PICTURES, .8, {'a.png': b'', 'b.png': b'', 'v.webm': _film(tmp_path / 'v.webm')})
    assert not r['uncopied'] and 'stands still' in r['canvas'][0]['note']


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

TRAIL = '''<!doctype html><body style="margin:0;background:#000"><canvas id=c width=400 height=100 style="display:block"></canvas><script>
const gl=c.getContext('webgl'),sh=(t,s)=>{const x=gl.createShader(t);gl.shaderSource(x,s);gl.compileShader(x);return x},
prog=f=>{const p=gl.createProgram();gl.attachShader(p,sh(gl.VERTEX_SHADER,'attribute vec2 p;varying vec2 u;void main(){u=p*.5+.5;gl_Position=vec4(p,0,1);}'));gl.attachShader(p,sh(gl.FRAGMENT_SHADER,'precision highp float;varying vec2 u;uniform sampler2D t;uniform float k;'+f));gl.linkProgram(p);return p},
step=prog('void main(){vec4 a=texture2D(t,u-vec2(4./400.,0.));gl_FragColor=u.x<4./400.?vec4(1.,k,0.,1.):a;}'),show=prog('void main(){gl_FragColor=texture2D(t,u);}');
const b=gl.createBuffer();gl.bindBuffer(gl.ARRAY_BUFFER,b);gl.bufferData(gl.ARRAY_BUFFER,new Float32Array([-1,-1,3,-1,-1,3]),gl.STATIC_DRAW);
const tex=[0,1].map(()=>{const t=gl.createTexture();gl.bindTexture(gl.TEXTURE_2D,t);gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,400,100,0,gl.RGBA,gl.UNSIGNED_BYTE,null);
for(const k of [gl.TEXTURE_MIN_FILTER,gl.TEXTURE_MAG_FILTER])gl.texParameteri(gl.TEXTURE_2D,k,gl.NEAREST);for(const k of [gl.TEXTURE_WRAP_S,gl.TEXTURE_WRAP_T])gl.texParameteri(gl.TEXTURE_2D,k,gl.CLAMP_TO_EDGE);
const f=gl.createFramebuffer();gl.bindFramebuffer(gl.FRAMEBUFFER,f);gl.framebufferTexture2D(gl.FRAMEBUFFER,gl.COLOR_ATTACHMENT0,gl.TEXTURE_2D,t,0);gl.clearColor(0,0,0,1);gl.clear(gl.COLOR_BUFFER_BIT);return[t,f]});
let n=0;const pass=(p,from,to,k)=>{gl.useProgram(p);gl.bindFramebuffer(gl.FRAMEBUFFER,to);gl.bindTexture(gl.TEXTURE_2D,from);gl.uniform1f(p.k??=gl.getUniformLocation(p,'k'),k);const a=gl.getAttribLocation(p,'p');gl.enableVertexAttribArray(a);gl.vertexAttribPointer(a,2,gl.FLOAT,false,0,0);gl.drawArrays(gl.TRIANGLES,0,3)};
(function run(){const a=tex[n%2],z=tex[(n+1)%2];pass(step,tex[0][0],tex[1][1],n/60);pass(step,tex[1][0],tex[0][1],n/60);pass(show,tex[0][0],null,0);n++;requestAnimationFrame(run)})()</script></body>'''


def test_an_effect_that_builds_on_its_last_picture_keeps_its_speed(tmp_path):
    """The page's bar grows 8 px per frame from its own last picture (as fluids and trails do). A screen faster than the
    recording asks for every frame twice, and a person jumps back: neither may move the bar on."""
    _record(tmp_path, TRAIL, 1.5)
    from playwright.sync_api import sync_playwright
    read = """ts => { for (const t of ts) __motionkSeek(t); const o = document.createElement('canvas'); o.width = 400; o.height = 100; const x = o.getContext('2d');
        x.drawImage(document.querySelector('canvas'), 0, 0); return x.getImageData(0, 50, 400, 1).data.filter((v, i) => i % 4 === 0 && v > 128).length; }"""
    f, got = 1000 / 30, {}
    with sync_playwright() as p:
        b = p.chromium.launch()
        for name, ts in dict(early=[20 * f], once=[k * f for k in range(1, 31)], twice=[k * f / 2 for k in range(2, 61)], back=[40 * f, 30 * f]).items():
            page = b.new_page()
            page.add_init_script('window.__motionk = 1')
            page.goto((tmp_path / 'out' / 'page.html').as_uri())
            got[name] = page.evaluate(read, ts)
        b.close()
    assert got['once'] - got['early'] == 80 and got['twice'] == got['back'] == got['once'], got


def test_a_value_looked_up_again_every_frame_is_still_one_value(tmp_path):
    lazy = PAGE.replace("const draw=()=>{const s=performance.now()/1000;", "const draw=()=>{const s=performance.now()/1000,[turn,grow,tint]=['uTurn','uGrow[0]','uTint'].map(u);")
    assert lazy != PAGE
    r = _record(tmp_path, lazy, 1.6)
    M = json.loads((tmp_path / 'out' / 'motion.json').read_text(encoding='utf-8'))
    for c, g in zip(r['canvas'], M['gl']['canvases']):
        assert c['off_worst'] < 1.0, c['off']
        assert len(g['segs']) <= 3, [(s['at'], s['n']) for s in g['segs']]      # not one stretch per frame
        ch = {x['p']: x for x in g['ch']}
        assert len(ch['gl|--uTurn']['s']) == 1 and ch['gl|--uGrow']['s'][0][4] == 'power2.out'
