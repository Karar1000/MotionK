"""Scenes drawn into a hidden picture first (glow, blur, colour) play between the recorded frames; a trail may not."""
import json

import pytest

from test_web_canvas import _record

# A bar runs to the right at 200 px/s. Like three.js, the passes never clear their picture: they paint all of it. `mix` is
# how much of the last picture stays: none for a glow, some for a trail.
PASSES = '''<!doctype html><body style="margin:0;background:#000"><canvas id=c width=400 height=60 style="display:block"></canvas><script>
const gl=c.getContext('webgl'),sh=(t,s)=>{const x=gl.createShader(t);gl.shaderSource(x,s);gl.compileShader(x);return x},
prog=f=>{const p=gl.createProgram();gl.attachShader(p,sh(gl.VERTEX_SHADER,'attribute vec2 p;varying vec2 u;void main(){u=p*.5+.5;gl_Position=vec4(p,0,1);}'));gl.attachShader(p,sh(gl.FRAGMENT_SHADER,'precision highp float;varying vec2 u;uniform sampler2D t,old;uniform float x,mixed;'+f));gl.linkProgram(p);
const l=n=>gl.getUniformLocation(p,n);return{p,x:l('x'),t:l('t'),old:l('old'),mixed:l('mixed')}},
bar=prog('void main(){gl_FragColor=vec4(vec3(step(abs(u.x*400.-x),10.)),1.);}'),keep=prog('void main(){gl_FragColor=max(texture2D(t,u),texture2D(old,u)*mixed);}'),
blur=prog('void main(){vec4 a=vec4(0.);for(int i=-4;i<5;i++)a+=texture2D(t,u+vec2(float(i)/400.,0.));gl_FragColor=a/9.;}');
gl.bindBuffer(gl.ARRAY_BUFFER,gl.createBuffer());gl.bufferData(gl.ARRAY_BUFFER,new Float32Array([-1,-1,3,-1,-1,3]),gl.STATIC_DRAW);gl.enableVertexAttribArray(0);gl.vertexAttribPointer(0,2,gl.FLOAT,false,0,0);
const T=[0,1,2,3].map(()=>{const t=gl.createTexture();gl.bindTexture(gl.TEXTURE_2D,t);gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,400,60,0,gl.RGBA,gl.UNSIGNED_BYTE,null);
for(const k of [gl.TEXTURE_MIN_FILTER,gl.TEXTURE_MAG_FILTER])gl.texParameteri(gl.TEXTURE_2D,k,gl.NEAREST);for(const k of [gl.TEXTURE_WRAP_S,gl.TEXTURE_WRAP_T])gl.texParameteri(gl.TEXTURE_2D,k,gl.CLAMP_TO_EDGE);
const f=gl.createFramebuffer();gl.bindFramebuffer(gl.FRAMEBUFFER,f);gl.framebufferTexture2D(gl.FRAMEBUFFER,gl.COLOR_ATTACHMENT0,gl.TEXTURE_2D,t,0);return{t,f}});
const pass=(p,to,a,b,x,m)=>{gl.bindFramebuffer(gl.FRAMEBUFFER,to);gl.useProgram(p.p);gl.activeTexture(gl.TEXTURE1);gl.bindTexture(gl.TEXTURE_2D,b);gl.activeTexture(gl.TEXTURE0);gl.bindTexture(gl.TEXTURE_2D,a);
gl.uniform1i(p.t,0);gl.uniform1i(p.old,1);gl.uniform1f(p.x,x);gl.uniform1f(p.mixed,m);gl.drawArrays(gl.TRIANGLES,0,3)};
let did=0;const flat=document.body.appendChild(document.createElement('canvas')).getContext('2d');
(function draw(){const s=performance.now()/1000,m=/*MIX*/0;requestAnimationFrame(draw);flat.fillRect(0,0,9,9*s);pass(bar,T[0].f,null,null,40+200*s,0);pass(keep,T[1].f,T[0].t,T[2].t,0,m);pass(blur,T[2].f,T[1].t,null,0,0);/*MORE*/pass(blur,null,T[2].t,null,0,0)/*SWAP*/})()</script></body>'''
READ = """ts => ts.map(t => { __motionkSeek(t); const o = document.createElement('canvas'); o.width = 400; o.height = 60; const x = o.getContext('2d');
    x.drawImage(document.querySelector('canvas'), 0, 0); const d = x.getImageData(0, 30, 400, 1).data; let n = 0, s = 0;
    for (let i = 0; i < 400; i++) { n += d[4 * i]; s += d[4 * i] * (i + .5); } return [s / n, n]; })"""
F = 1000 / 30


def _play(tmp_path, *lists):
    from playwright.sync_api import sync_playwright
    out = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        for ts in lists:
            page = b.new_page()
            page.add_init_script('window.__motionk = 1')
            page.goto((tmp_path / 'out' / 'page.html').as_uri())
            out.append(page.evaluate(READ, ts))
        b.close()
    return out


def _canvas(tmp_path):
    return json.loads((tmp_path / 'out' / 'motion.json').read_text(encoding='utf-8'))['gl']['canvases'][0]


SWAP = ';[T[1],T[2]]=[T[2],T[1]]'                                        # as three.js does: every other frame uses the other picture


@pytest.mark.parametrize('swap', ['', SWAP])
def test_a_scene_with_passes_moves_between_the_recorded_frames(tmp_path, swap):
    r = _record(tmp_path, PASSES.replace('/*SWAP*/', swap), 1.2)
    assert not r['uncopied'] and r['canvas'][0]['off_worst'] < 1 and r['canvas'][0]['held'] == 0
    ts = [k * F / 4 for k in range(8, 120)]
    ahead, back = _play(tmp_path, ts, ts[::-1])
    for got in (ahead, back[::-1]):
        off = [abs(x - (40 + .2 * t)) for (x, _), t in zip(got, ts)]
        assert max(off) < .6, off                                  # holding a frame is up to 5 px off


@pytest.mark.parametrize('mix, swap', [('.9', ''), ('.9', SWAP), ('s<.6?0:.9', '')])
def test_a_trail_is_never_drawn_twice(tmp_path, mix, swap):
    """The last one gives the same commands all along, and only becomes a trail halfway."""
    r = _record(tmp_path, PASSES.replace('/*MIX*/0', mix).replace('/*SWAP*/', swap), 1.2)
    assert r['canvas'][0]['off_worst'] < 1 and _canvas(tmp_path)['keeps'] and r['canvas'][0]['held'] == 36
    whole = [k * F for k in range(1, 35)]
    once, twice, back = _play(tmp_path, whole, [t + d for t in whole for d in (0, F / 2)], whole + [30 * F])
    assert [v for v in twice[::2]] == once and back[-1] == once[29]


def test_only_the_part_with_a_trail_is_held(tmp_path):
    """Another pass from .6 s on makes it another list of commands: before it the scene stays smooth."""
    page = PASSES.replace('/*MIX*/0', 's<.6?0:.9').replace('/*MORE*/', 'if(s>=.6)pass(blur,T[3].f,T[2].t,null,0,0);')
    _record(tmp_path, page, 1.2)
    segs = _canvas(tmp_path)['segs']
    assert not segs[0]['keeps'] and segs[-1]['keeps'], [(s['at'], s['n'], s['keeps']) for s in segs]
    whole = [k * F for k in range(1, 35)]
    once, twice = _play(tmp_path, whole, [t + d for t in whole for d in (0, F / 2)])
    assert twice[::2] == once and abs(twice[21][0] - (40 + .2 * 11.5 * F)) < .6


def test_a_hidden_picture_made_once_does_not_hold_the_rest(tmp_path):
    """Light and reflections are often worked out in one early frame and used in all that follow."""
    page = PASSES.replace('/*MORE*/', 'if(!did&&s>.15){did=1;pass(bar,T[3].f,null,null,350,0)}').replace("pass(blur,null,T[2].t,null,0,0)", "pass(keep,null,T[2].t,T[3].t,0,1)")
    r = _record(tmp_path, page, 1.2)
    assert r['canvas'][0]['off_worst'] < 1 and 0 < r['canvas'][0]['held'] <= 4, r['canvas'][0]['held']
    whole = [k * F for k in range(1, 35)]
    once, twice = _play(tmp_path, whole, [t + d for t in whole for d in (0, F / 2)])
    assert twice[::2] == once and once[30][1] > 1.5 * once[1][1]                    # the picture that was made once is there
