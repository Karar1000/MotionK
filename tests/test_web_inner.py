"""Things inside a page that its elements' styles do not tell: a box scrolled by a script, what fields show, and a scene with a lot of data."""
import json

import cv2
import numpy as np

from test_web_canvas import _record


def test_a_box_scrolled_by_a_script(tmp_path):
    """Tickers and carousels do this. The second box is scrolled once, before the first picture, and stays there."""
    page = '''<!doctype html><style>body{margin:0}div{overflow:hidden;width:600px;height:100px;scroll-behavior:smooth;scroll-snap-type:x mandatory}p{margin:0;width:3000px;height:100px;background:linear-gradient(90deg,#000 10%,#fff 10%,#fff 20%,#00f 20%,#00f 60%,#0a0 60%)}</style>
<div id=a><p></p></div><div id=b><p></p></div><script>b.scrollTo({left:1500,behavior:'instant'});(function f(){requestAnimationFrame(f);const s=performance.now()/1000;if(s>.2)a.scrollTo({left:Math.round(300*(s-.2)),behavior:'instant'})})()</script>'''
    r = _record(tmp_path, page, 1.2)
    assert r['checked'] == 100 and r['off_worst'] < .1, r['off']
    M = json.loads((tmp_path / 'out' / 'motion.json').read_text(encoding='utf-8'))
    c, = [c for c in M['ch'] if c['p'] == '#scroll']
    assert len(c['s']) <= 2 and abs(c['s'][0][0] - 200) < 40, c                      # one move, not one step per frame
    f = cv2.imread(str(tmp_path / 'out' / 'ours' / 'frames' / '000030.png'))
    assert (f[150, :250] == [255, 0, 0]).all() and (f[150, 350:600] == [0, 170, 0]).all()


def test_what_fields_show(tmp_path):
    page = '''<!doctype html><body style="font:30px sans-serif"><input id=a><input id=n type=range max=100><input id=k type=checkbox><textarea id=t></textarea><select id=s><option>one<option>two</select><input type=password id=w><script>
a.value='set once';t.value='words';s.value='two';w.value='secret';(function f(){requestAnimationFrame(f);const v=performance.now()/10;n.value=v;k.checked=v>40})()</script></body>'''
    r = _record(tmp_path, page.replace('id=w>', 'id=w style="display:none">'), .8)
    assert r['off_worst'] < .05 and r['checked'] == 100, r['off']
    text = ''.join(p.read_text(encoding='utf-8') for p in (tmp_path / 'out' / 'page.html', tmp_path / 'out' / 'motion.json', tmp_path / 'out' / 'original' / 'watch.json'))
    assert 'set once' in text and 'secret' not in text


def test_a_scene_with_much_data_is_kept_and_zipped(tmp_path):
    """Pictures unpacked by the page itself reach the graphics card as plain numbers, 4 MB each."""
    page = '''<!doctype html><body style="margin:0"><canvas id=c width=400 height=300 style="display:block"></canvas><script>
const g=c.getContext('webgl2'),p=g.createProgram(),sh=(t,s)=>{const o=g.createShader(t);g.shaderSource(o,'#version 300 es\\n'+s);g.compileShader(o);g.attachShader(p,o)};
sh(g.VERTEX_SHADER,'in vec2 a;out vec2 v;void main(){v=a;gl_Position=vec4(a*2.-1.,0.,1.);}');sh(g.FRAGMENT_SHADER,'precision highp float;in vec2 v;uniform float s;uniform sampler2D t;out vec4 o;void main(){o=texture(t,fract(v+vec2(s,0.)));}');
g.linkProgram(p);g.useProgram(p);g.bindBuffer(g.ARRAY_BUFFER,g.createBuffer());g.bufferData(g.ARRAY_BUFFER,new Float32Array([0,0,2,0,0,2]),g.STATIC_DRAW);const l=g.getAttribLocation(p,'a');g.enableVertexAttribArray(l);g.vertexAttribPointer(l,2,g.FLOAT,false,0,0);
const T=Array.from({length:13},(_,k)=>{const d=new Uint8Array(4<<20);for(let i=0;i<d.length;i+=4){const x=(i>>2)%1024,y=i>>12;d[i]=x*k>>3;d[i+1]=y>>2;d[i+2]=20*k;d[i+3]=255}
const t=g.createTexture();g.bindTexture(g.TEXTURE_2D,t);g.texStorage2D(g.TEXTURE_2D,1,g.RGBA8,1024,1024);g.texSubImage2D(g.TEXTURE_2D,0,0,0,1024,1024,g.RGBA,g.UNSIGNED_BYTE,d);g.texParameteri(g.TEXTURE_2D,g.TEXTURE_MIN_FILTER,g.NEAREST);return t});
const u=g.getUniformLocation(p,'s');(function f(){requestAnimationFrame(f);const s=performance.now()/1000;g.bindTexture(g.TEXTURE_2D,T[Math.floor(s*20)%13]);g.uniform1f(u,s/4);g.drawArrays(g.TRIANGLES,0,3)})()</script></body>'''
    r = _record(tmp_path, page, .7)
    assert not r['uncopied'] and r['checked'] == 100 and r['canvas'][0]['off_worst'] < .5, (r['uncopied'], r['canvas'])
    assert (tmp_path / 'out' / 'page.html').stat().st_size < 5e6                      # of 55 MB
    f = cv2.imread(str(tmp_path / 'out' / 'ours' / 'frames' / '000012.png'))[:300, :400]
    assert np.ptp(f[..., 1]) > 200


def test_a_value_that_is_no_number(tmp_path):
    """A page with a mistake in it still looks like something: activetheory.net gives its shader a transition that is not a number."""
    page = '''<!doctype html><body style="margin:0"><canvas id=c width=400 height=300 style="display:block"></canvas><script>
const g=c.getContext('webgl'),p=g.createProgram(),sh=(t,s)=>{const o=g.createShader(t);g.shaderSource(o,s);g.compileShader(o);g.attachShader(p,o)};
sh(g.VERTEX_SHADER,'attribute vec2 a;void main(){gl_Position=vec4(a*2.-1.,0.,1.);}');sh(g.FRAGMENT_SHADER,'precision highp float;uniform float u,w;void main(){gl_FragColor=vec4(u<1.?1.:0.,w<1.?1.:0.,1.,1.);}');
g.linkProgram(p);g.useProgram(p);g.bindBuffer(g.ARRAY_BUFFER,g.createBuffer());g.bufferData(g.ARRAY_BUFFER,new Float32Array([0,0,2,0,0,2]),g.STATIC_DRAW);const l=g.getAttribLocation(p,'a');g.enableVertexAttribArray(l);g.vertexAttribPointer(l,2,g.FLOAT,false,0,0);
const [u,w]=['u','w'].map(n=>g.getUniformLocation(p,n));(function f(){requestAnimationFrame(f);const s=performance.now()/1000;if(s<.3){g.uniform1f(u,s);g.uniform1f(w,s)}else{g.uniform1f(u,0/0);g.uniform1f(w,undefined)}g.drawArrays(g.TRIANGLES,0,3)})()</script></body>'''
    r = _record(tmp_path, page, .7)
    f = [cv2.imread(str(tmp_path / 'out' / w / 'frames' / '000015.png'))[100, 100].tolist() for w in ('original', 'ours')]
    assert f[0] == f[1] and r['canvas'][0]['off_worst'] == 0, (f, r['canvas'][0]['off'])
    last = json.loads((tmp_path / 'out' / 'motion.json').read_text(encoding='utf-8'))['gl']['canvases'][0]['segs'][-1]['ops']
    given = [v if isinstance(v, float) else v['k'][-1] for op in last if op[0] == 'uniform1f' for v in op[3][1:]]
    assert len(given) == 2 and all(v != v for v in given), last                         # what that looks like is up to the graphics card


def test_a_picture_made_of_letters(tmp_path):
    page = '''<!doctype html><body><pre id=p style="font:10px monospace"></pre><script>(function f(){requestAnimationFrame(f);const n=Math.floor(performance.now()/2);p.textContent=('/'.repeat(59)+'\\n').repeat(40).slice(0,60*Math.floor(n/10))})()</script></body>'''
    r = _record(tmp_path, page, .8)
    assert r['off_worst'] < .05, r['off']
