"""2D canvases moved again without the page's scripts: the pages here are ours, so we know what should come out."""
import json

from motiontrack.studio import site
from motiontrack.web import drawmotion
from test_web_canvas import _record

HEAD = '<!doctype html><html><body style="margin:0;background:#fff;height:1600px">'
EASE = 'const at=()=>performance.now()/1000,ease=(s,a,b)=>1-(1-Math.min(1,Math.max(0,(s-a)/(b-a))))**3;'
# a circle that grows and changes colour, things that turn (save/restore), a gradient, words, a kept path, a pixel ratio of 2
SHAPES = HEAD + '<canvas id=c width=800 height=600 style="width:400px;height:300px"></canvas><script>' + EASE + '''
const x=c.getContext('2d'),star=new Path2D();for(let i=0;i<5;i++)star.lineTo(40*Math.cos(i*2.513),40*Math.sin(i*2.513));star.closePath();
(function draw(){const s=at(),e=ease(s,.2,1);requestAnimationFrame(draw);x.setTransform(2,0,0,2,0,0);x.clearRect(0,0,400,300);
x.fillStyle=`rgba(255, ${Math.round(200*e)}, 0, ${.2+.8*e})`;x.beginPath();x.arc(60+200*e,80,10+30*e,0,Math.PI*2);x.fill();
x.save();x.translate(300,200);x.rotate(s*2);const g=x.createLinearGradient(-40,0,40,0);g.addColorStop(0,'#f00');g.addColorStop(1,'#00f');x.fillStyle=g;x.fillRect(-40,-20,80,40);x.restore();
x.save();x.translate(80,220);x.rotate(-s);x.strokeStyle='#080';x.lineWidth=3;x.stroke(star);x.restore();
x.fillStyle='#000';x.font='20px sans-serif';x.fillText('count '+Math.floor(s*10),150,280)})()</script></body></html>'''
# every frame a half clear layer over the last picture: the picture depends on all frames before it
TRAILS = HEAD + '<canvas id=c width=400 height=300 style="display:block"></canvas><script>' + EASE + '''
const x=c.getContext('2d');x.fillStyle='#000';x.fillRect(0,0,400,300);
(function draw(){const s=at();requestAnimationFrame(draw);x.fillStyle='rgba(0,0,0,0.1)';x.fillRect(0,0,400,300);x.fillStyle='#fff';x.beginPath();x.arc(200+150*Math.cos(s*3),150+100*Math.sin(s*3),12,0,7);x.fill()})()</script></body></html>'''
# a hidden canvas drawn first and put on the visible one, a picture from the page, and dots that come and go
HELPER = HEAD + '<canvas id=c width=400 height=300></canvas><script>' + EASE + '''
const x=c.getContext('2d'),h=document.createElement('canvas'),y=h.getContext('2d');h.width=h.height=100;const pic=new Image();
pic.src="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='40' height='40'%3E%3Crect width='40' height='40' fill='teal'/%3E%3C/svg%3E";
(function draw(){const s=at(),e=ease(s,.2,1);requestAnimationFrame(draw);y.clearRect(0,0,100,100);y.fillStyle='#c0f';y.beginPath();y.arc(50,50,10+35*e,0,7);y.fill();
c.width=400;x.drawImage(h,150,100);x.globalAlpha=e;x.drawImage(pic,20,20+200*e,40,40);x.globalAlpha=1;x.fillStyle='#222';for(let i=0;i<20+Math.floor(s*8);i++)x.fillRect(10+i*11,280-10*Math.abs(Math.sin(s*4+i)),6,6)})()</script></body></html>'''


def _motion(tmp_path):
    return json.loads((tmp_path / 'out' / 'motion.json').read_text(encoding='utf-8'))


def test_shapes_move_without_the_pages_scripts(tmp_path):
    r = _record(tmp_path, SHAPES, 1.6)
    page = (tmp_path / 'out' / 'page.html').read_text(encoding='utf-8')
    assert page.count('<script') == 1 and 'Math.cos(i*2.513)' not in page
    assert not r['uncopied'] and len(r['canvas']) == 1
    assert r['canvas'][0]['off_worst'] < 1.0, r['canvas'][0]['off']
    M = _motion(tmp_path)
    ch = {c['p']: c for c in M['gl']['canvases'][0]['ch']}
    circle = ch['gl|--circle']
    assert len(circle['s']) == 1 and circle['s'][0][4] == 'power2.out'
    assert abs(circle['s'][0][0] - 200) < 8 and abs(circle['s'][0][1] - 1000) < 8
    assert all(c['s'][0][4] == 'none' and len(c['s']) == 1 for p, c in ch.items() if 'rotate' in p)
    assert any(m['what'] == 'circle: x 60 → 260, radius 10 → 40' for m in site.moves(M)), [m['what'] for m in site.moves(M)]


def test_a_picture_that_builds_on_the_last_one(tmp_path):
    r = _record(tmp_path, TRAILS, 1.4)
    assert not r['uncopied'] and r['canvas'][0]['off_worst'] < 1.0, r['canvas'][0]['off']
    assert _motion(tmp_path)['gl']['canvases'][0]['segs'][-1]['keeps']
    from playwright.sync_api import sync_playwright
    read = """ts => { for (const t of ts) __motionkSeek(t); return [...document.querySelector('canvas').getContext('2d').getImageData(0, 0, 400, 300).data.filter((v, i) => i % 4 === 0)]; }"""
    f, got = 1000 / 30, {}
    with sync_playwright() as p:
        b = p.chromium.launch()
        for name, ts in dict(once=[k * f for k in range(1, 31)], jump=[30 * f], twice=[k * f / 2 for k in range(2, 61)], back=[40 * f, 30 * f]).items():
            pg = b.new_page()
            pg.add_init_script('window.__motionk = 1')
            pg.goto((tmp_path / 'out' / 'page.html').as_uri())
            got[name] = pg.evaluate(read, ts)
        b.close()
    assert got['once'] == got['jump'] == got['back']
    assert max(abs(a - b) for a, b in zip(got['once'], got['twice'])) <= 3


def test_hidden_canvases_and_pictures_take_part(tmp_path):
    r = _record(tmp_path, HELPER, 1.6)
    assert not r['uncopied'] and len(r['canvas']) == 1, r['uncopied']
    assert r['canvas'][0]['off_worst'] < 1.0, r['canvas'][0]['off']


def test_a_hidden_canvas_may_be_an_offscreen_one(tmp_path):
    off = HELPER.replace("h=document.createElement('canvas')", 'h=new OffscreenCanvas(9,9)')
    assert off != HELPER
    r = _record(tmp_path, off, 1.0)
    assert not r['uncopied'] and r['canvas'][0]['off_worst'] < 1.0, (r['uncopied'], r['canvas'])


def test_things_made_for_one_frame_get_the_same_number_in_every_frame():
    f = lambda i, v: [['whole', None, 0, []], ['createLinearGradient', i, 0, [0, 0, v, 0]], ['addColorStop', None, i, [0, '#fff']], ['=fillStyle', None, 0, [{'o': i}]], ['fillRect', None, 0, [0, 0, 9, 9]]]
    c = dict(id=3, kind='2d', attrs={}, size=[9, 9], self=1, rest=['a'] * 12, frames=[f(10 + k, 5 + k) for k in range(12)])
    g = drawmotion.fit_canvas(c, 12, 100.0)
    assert len(g['segs']) == 1 and not g['segs'][0]['keeps'] and g['since'][-1] == 11
    assert [x['s'][0][4] for x in g['ch']] == ['none']


# bars as a chart library draws them: already on their way at the first frame, timed with Date.now()
BARS = HEAD + '''<canvas id=c width=400 height=300></canvas><script>const x=c.getContext('2d'),t0=Date.now();
(function draw(){const p=Math.min(1,(Date.now()-t0)/700),e=1-(1-p)**4;if(p<1)requestAnimationFrame(draw);x.clearRect(0,0,400,300);
for(let i=0;i<30;i++){x.fillStyle='#06c';x.beginPath();x.rect(10+i*12,280-e*(40+i*7),8,e*(40+i*7));x.fill()}})()</script></body></html>'''


def test_a_library_that_counts_whole_milliseconds(tmp_path):
    r = _record(tmp_path, BARS, 1.2)
    assert not r['uncopied'] and r['canvas'][0]['off_worst'] < .5, r['canvas'][0]['off']
    ch = _motion(tmp_path)['gl']['canvases'][0]['ch']
    assert len(ch) == 30 and all(len(c['s']) == 1 and c['s'][0][4] == 'power3.out' and c['ms'] for c in ch)
    assert all(abs(c['s'][0][1] - c['s'][0][0] - 700) < 2 for c in ch)


def test_a_line_that_becomes_another_line_does_not_fly_there():
    rows = [[10 + 2 * k, 50] for k in range(6)] + [[300 + 2 * k, 80] for k in range(6)]
    assert drawmotion._cuts(rows) == [5]
    assert drawmotion._cuts([[100 * (1 - .7 ** k), 0] for k in range(12)]) == []


# things that are easy to get wrong: each draws its own block, so a mistake cannot hide
ODD = HEAD + '<canvas id=c width=400 height=300></canvas><script>' + EASE + '''
const P=CanvasRenderingContext2D.prototype,own=P.fillRect;P.pill=function(a,b,w,h){this.beginPath();this.rect(a,b,w,h);this.arc(a+w,b+h/2,h/2,0,7);this.fill('evenodd')};   // a page's own command
P.fillRect=function(a,b,w,h){own.call(this,a,b,w+4,h)};                                                                  // and one it replaced
const x=c.getContext('2d'),mk=()=>{const e=document.createElement('canvas');e.width=e.height=60;return e.getContext('2d')},A=mk(),B=mk(),late=new Image();
B.globalAlpha=.3;B.fillStyle='#f00';
(function draw(){const s=at();requestAnimationFrame(draw);x.clearRect(0,0,400,300);x.fillStyle='#000';x.font='20px sans-serif';
x.fillText('words',10,30,undefined);                                                        // a width that is not given is not 0
x.beginPath();x.moveTo(10,60);x.lineTo(60,60+20*s);x.lineTo(NaN,0);x.lineTo(110,60);x.lineWidth=NaN;x.stroke();             // a gap in a chart
if(s>.2&&!late.src)late.src="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='40' height='40'%3E%3Crect width='40' height='40' fill='teal'/%3E%3C/svg%3E";x.drawImage(late,150,20);
if(s<.35)B.fillRect(0,0,30,30);A.clearRect(0,0,60,60);A.drawImage(B.canvas,10,10);x.drawImage(A.canvas,220,20);x.drawImage(B.canvas,300,20);  // one helper, used by two
x.fillStyle='#06c';x.pill(20+60*s,150,80,40);x.fillRect(20,230,60+60*s,20)})()</script></body></html>'''


def test_what_a_page_leaves_out_or_changes(tmp_path):
    r = _record(tmp_path, ODD, 1.0)
    assert not r['uncopied'], r['uncopied']
    assert r['canvas'][0]['off_worst'] < .5, r['canvas'][0]['off']


def test_things_in_one_canvas_are_listed_once():
    mv = [dict(id=3, p=f'gl|--box {k}', t0=0, t1=1000, ease='power3.out', what=f'box{" %d" % k if k > 1 else ""}: y {k} → 9') for k in range(1, 6)]
    g, = site.groups(mv, {3: ['canvas', '', '', -1]}, 1000 / 30)
    assert g['ids'] == [3] and g['n'] == 1 and len(g['names']) == 1 and g['what'].startswith('5 alike, the first: box: y 1')
