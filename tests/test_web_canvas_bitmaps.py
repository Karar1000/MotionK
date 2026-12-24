"""Pictures that reach a canvas through createImageBitmap, as three.js loads those inside a .glb model."""
import json

import cv2
import numpy as np

from test_web_canvas import _picture, _record

# Eight pictures side by side, each made another way, that move together. WebGL is told to turn pictures upside down and
# to multiply their colours by their opacity: the browser does neither for an ImageBitmap, so a copy may not do it either.
SCENE = '''<!doctype html><html><body style="margin:0;background:#224;height:1600px"><canvas id=c width=800 height=400 style="display:block"></canvas><script>
const g=c.getContext('webgl'),p=g.createProgram(),sh=(t,s)=>{const o=g.createShader(t);g.shaderSource(o,s);g.compileShader(o);g.attachShader(p,o)};
sh(g.VERTEX_SHADER,'attribute vec2 a;uniform vec2 uAt;varying vec2 v;void main(){v=a;gl_Position=vec4(a*vec2(.44,.8)+uAt,0.,1.);}');
sh(g.FRAGMENT_SHADER,'precision mediump float;uniform sampler2D t;varying vec2 v;void main(){vec4 c=texture2D(t,v);gl_FragColor=vec4(c.rgb*.8+c.a*.2,1.);}');g.linkProgram(p);g.useProgram(p);
g.bindBuffer(g.ARRAY_BUFFER,g.createBuffer());g.bufferData(g.ARRAY_BUFFER,new Float32Array([0,0,1,0,0,1,1,1]),g.STATIC_DRAW);g.enableVertexAttribArray(0);g.vertexAttribPointer(0,2,g.FLOAT,false,0,0);
g.pixelStorei(g.UNPACK_FLIP_Y_WEBGL,true);g.pixelStorei(g.UNPACK_PREMULTIPLY_ALPHA_WEBGL,true);
const at=g.getUniformLocation(p,'uAt'),tex=[],blob=u=>fetch(u).then(r=>r.blob()),load=u=>new Promise(r=>{const i=new Image();i.onload=()=>r(i);i.src=u});
const make=async()=>{const a=await blob('a.png'),b=await blob('b.png'),i=await load('a.png'),k=document.createElement('canvas');k.width=k.height=64;const x=k.getContext('2d');x.fillStyle='rgba(255,120,0,.5)';x.fillRect(0,0,64,40);x.fillStyle='#0cf';x.fillRect(0,0,20,20);
return Promise.all([createImageBitmap(a,{premultiplyAlpha:'none',colorSpaceConversion:'none'}),createImageBitmap(a,{imageOrientation:'flipY'}),createImageBitmap(b,{premultiplyAlpha:'none'}),createImageBitmap(b),
createImageBitmap(a,40,20,60,50),createImageBitmap(b,{resizeWidth:32,resizeHeight:32,resizeQuality:'high'}),createImageBitmap(i,{imageOrientation:'flipY'}),createImageBitmap(k)])};
make().then(all=>{for(const b of all){const t=g.createTexture();g.bindTexture(g.TEXTURE_2D,t);for(const k of [g.TEXTURE_WRAP_S,g.TEXTURE_WRAP_T])g.texParameteri(g.TEXTURE_2D,k,g.CLAMP_TO_EDGE);
g.texParameteri(g.TEXTURE_2D,g.TEXTURE_MIN_FILTER,g.LINEAR);g.texImage2D(g.TEXTURE_2D,0,g.RGBA,g.RGBA,g.UNSIGNED_BYTE,b);b.close();tex.push(t)}});
(function draw(){const s=performance.now()/1000;requestAnimationFrame(draw);g.clear(g.COLOR_BUFFER_BIT);tex.forEach((t,n)=>{g.bindTexture(g.TEXTURE_2D,t);g.uniform2f(at,-.98+(n%4)*.5,(n<4?.05:-.95)+.1*s);g.drawArrays(g.TRIANGLE_STRIP,0,4)})})()</script></body></html>'''


def _png(img):
    return cv2.imencode('.png', img)[1].tobytes()


def _clear(seed, w=160, h=120):
    """A picture whose opacity goes from nothing to full."""
    return np.dstack([_picture(seed, w, h), np.tile(np.linspace(0, 255, w).astype(np.uint8), (h, 1))])


def _motion(tmp_path):
    return json.loads((tmp_path / 'out' / 'motion.json').read_text(encoding='utf-8'))


def _tiles(path):
    f = cv2.imread(str(path))[:400]
    return [f[y:y + 130, x:x + 160] for y in (30, 230) for x in (10, 210, 410, 610)]


def test_every_way_of_making_a_bitmap_looks_the_same(tmp_path):
    r = _record(tmp_path, SCENE, 1.0, {'a.png': _png(_picture(1)), 'b.png': _png(_clear(2))})
    assert not r['uncopied'], r['uncopied']
    off = [round(float(np.abs(a.astype(int) - b).mean()), 2) for a, b in zip(*(_tiles(tmp_path / 'out' / d / 'frames' / '000020.png') for d in ('original', 'ours')))]
    assert all(t.std() > 10 for t in _tiles(tmp_path / 'out' / 'original' / 'frames' / '000020.png'))      # the page itself really drew them
    assert max(off) < 1, off


def test_big_pictures_of_a_model_fit_in_the_copy(tmp_path):
    """Four of 2048 px are 67 MB as plain numbers, more than we keep, and a few MB as the files they came in."""
    big = SCENE.replace("return Promise.all([", "return Promise.all(['a.png','b.png','c.png','d.png'].map(async u=>createImageBitmap(await blob(u),{premultiplyAlpha:'none'})));([")
    assert big != SCENE
    files = {f'{n}.png': _png(_picture(k, 2048, 2048)) for k, n in enumerate('abcd')}
    r = _record(tmp_path, big, .6, files)
    assert not r['uncopied'] and r['canvas'][0]['off_worst'] < 1, (r['uncopied'], r['canvas'])
    assert sum(len(b[1]) for b in _motion(tmp_path)['gl']['blobs']) < 1.4 * sum(map(len, files.values())) + 5000


# two bitmaps that take turns in one texture, one that a worker made (we never see its file), and one drawn on a 2D canvas
TURNS = SCENE.replace("return Promise.all([", """const w=new Worker(URL.createObjectURL(new Blob(['onmessage=async e=>{const b=await createImageBitmap(e.data,{premultiplyAlpha:"none"});postMessage(b,[b])}'])));
w.postMessage(b);const far=await new Promise(r=>w.onmessage=e=>r(e.data));flat.getContext('2d').drawImage(await createImageBitmap(b,{imageOrientation:'flipY'}),20,10);
two=[await createImageBitmap(a),await createImageBitmap(b,{premultiplyAlpha:'none'})];return [two[0],far].map(x=>x);([""").replace('b.close();', '').replace(
    "tex.forEach((t,n)=>{g.bindTexture(g.TEXTURE_2D,t);", "tex.forEach((t,n)=>{g.bindTexture(g.TEXTURE_2D,t);if(!n)g.texImage2D(g.TEXTURE_2D,0,g.RGBA,g.RGBA,g.UNSIGNED_BYTE,two[Math.floor(s*5)%2]);").replace(
    'const g=c.', 'let two;const g=c.').replace('</canvas><script>', '</canvas><canvas id=flat width=300 height=150></canvas><script>')


def test_bitmaps_that_take_turns_come_from_a_worker_or_go_on_a_2d_canvas(tmp_path):
    r = _record(tmp_path, TURNS, .8, {'a.png': _png(_picture(1)), 'b.png': _png(_clear(2))})
    assert not r['uncopied'] and len(r['canvas']) == 2 and max(c['off_worst'] for c in r['canvas']) < 1, (r['uncopied'], r['canvas'])
    M = _motion(tmp_path)
    assert len(M['gl']['bitmaps']) == 3 and all(len(c['segs']) <= 3 for c in M['gl']['canvases'])
    # and from disk, without the site
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(viewport=dict(width=800, height=600))
        page.add_init_script('window.__motionk = 1; const get = HTMLCanvasElement.prototype.getContext; HTMLCanvasElement.prototype.getContext = function (k, o) { return get.call(this, k, { ...o, preserveDrawingBuffer: true }) }')
        page.route('**/*', lambda x: x.continue_() if x.request.url.startswith('file:') else x.abort())
        page.goto((tmp_path / 'out' / 'page.html').as_uri())
        page.evaluate('() => window.__motionkReady.then(() => __motionkSeek(500))')
        img = cv2.imdecode(np.frombuffer(page.screenshot(), np.uint8), 1)
        b.close()
    want = cv2.imread(str(tmp_path / 'out' / 'original' / 'frames' / '000015.png'))
    assert np.abs(img.astype(int) - want).mean() < .5
