"""Eyes, ears and ruler: each test makes a film whose movement is known and asks the tools what they see."""
import shutil
import subprocess

import numpy as np
import pytest

from motiontrack.eyes.follow import bez, follow
from motiontrack.eyes.look import crop_of, look, when
from motiontrack.eyes.source import Source
from motiontrack.eyes.study import study

cv2 = pytest.importorskip('cv2')
pytestmark = pytest.mark.skipif(not shutil.which('ffmpeg'), reason='ffmpeg is needed')
W, H, FPS = 640, 360, 30


def write(path, frame, dur, sound=None):
    p = subprocess.Popen(['ffmpeg', '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{W}x{H}', '-r', str(FPS), '-i', '-', *(['-i', str(sound)] if sound else []), '-c:v', 'libx264', '-crf', '8', '-pix_fmt', 'yuv444p', *(['-c:a', 'aac', '-shortest'] if sound else []), str(path)], stdin=subprocess.PIPE)
    for i in range(round(dur * FPS)):
        p.stdin.write(frame(i / FPS).tobytes())
    p.stdin.close()
    assert p.wait() == 0
    return str(path)


def card(x, y, s=1., turn=0., o=1., ground=(244, 244, 248)):
    """A card with a few marks on it, placed to a fraction of a pixel."""
    a = np.full((80, 120, 3), (40, 90, 250), np.uint8)
    cv2.rectangle(a, (12, 14), (70, 26), (255, 255, 255), -1)
    cv2.circle(a, (94, 54), 14, (250, 60, 170), -1)
    m = cv2.getRotationMatrix2D((59.5, 39.5), -turn, s) + [[0, 0, x - 59.5], [0, 0, y - 39.5]]
    f = np.full((H, W, 3), ground, np.float32)
    k = cv2.warpAffine(np.ones((80, 120), np.float32), m, (W, H), flags=cv2.INTER_LINEAR)[..., None] * o
    return (f * (1 - k) + cv2.warpAffine(a.astype(np.float32), m, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE) * k).round().astype(np.uint8)


def test_follow_gives_back_the_easing(tmp_path):
    e = lambda t: float(bez(np.clip((t - .5) / 1., 0, 1), .16, 1, .3, 1))
    with Source(write(tmp_path / 'a.mp4', lambda t: card(120 + 360 * e(t), 150, 1 + .5 * e(t), 20 * e(t)), 2.5)) as s:
        _, im, d = follow(s, 2.2, first=0, last=2.5, width=W)
    m = {q['what']: q for q in d['things'][0]['moves']}
    assert set(m) == {'x', 'scale', 'turn'}, m
    assert abs(m['x']['from'] - 120) < 1.5 and abs(m['x']['to'] - 480) < 1.5 and abs(m['x']['start'] - .5) < .05 and abs(m['x']['seconds'] - 1) < .12
    assert 'out-expo' in m['x']['ease'] or m['x']['error'] < 2
    assert abs(m['scale']['to'] / m['scale']['from'] - 1.5) < .02 and abs(m['turn']['to'] - m['turn']['from'] - 20) < .5
    assert im.width > 1000


def test_follow_sees_springs_and_fades(tmp_path):
    k, c = 200., 12.
    w, z = np.sqrt(k), c / 2 / np.sqrt(k)
    m = w * np.sqrt(1 - z * z)
    g = lambda t: 1 - np.exp(-z * w * t) * (np.cos(m * t) + z * w / m * np.sin(m * t)) if t > 0 else 0.
    with Source(write(tmp_path / 'b.mp4', lambda t: card(320, 260 - 120 * g(t - .4), o=1.), 2.5)) as s:
        r = follow(s, 2.3, first=0, last=2.5, width=W)[2]['things'][0]['moves']
    y = next(q for q in r if q['what'] == 'y')
    assert 'spring' in y['ease'] and abs(float(y['ease'].split('stiffness ')[1].split(',')[0]) - k) < 25, y
    with Source(write(tmp_path / 'c.mp4', lambda t: card(320, 180, o=float(np.clip((t - .5) / .8, 0, 1))), 2)) as s:
        r = follow(s, 1.8, first=0, last=2, width=W)[2]['things'][0]['moves']
    assert [q['what'] for q in r] == ['opacity'] and abs(r[0]['to'] - 1) < .05, r


def test_study_finds_every_change_even_a_small_word(tmp_path):
    from motiontrack.film import sound as snd

    def frame(t):
        f = np.full((H, W, 3), 250, np.uint8)
        cv2.putText(f, ('ONE', 'TWO', 'SIX', 'TEN')[int(t)], (290 + int(4 * (t % 1)), 185), cv2.FONT_HERSHEY_SIMPLEX, .8, (20, 20, 20), 2, cv2.LINE_AA)
        return f
    T = snd.Track(4)
    for i in range(8):
        T.add(i * .5, snd.kick(), .7)
    snd.save(tmp_path / 's.wav', T.x)
    with Source(write(tmp_path / 'd.mp4', frame, 4, tmp_path / 's.wav')) as s:
        r = study(s)[0]
    assert np.allclose([c['t'] for c in r['changes']], [1, 2, 3], atol=.05), r['changes']
    assert abs(r['sound']['beat']['bpm'] % 60 - 0) < 1.5 or abs(r['sound']['beat']['bpm'] % 60 - 60) < 1.5
    assert r['colours'][0][0] in ('#fafafa', '#f9f9f9', '#fbfbfb')


def test_look_crops_and_labels(tmp_path):
    p = write(tmp_path / 'e.mp4', lambda t: card(320, 180), .5)
    assert crop_of([0, 0, .5, .5], W, H) == (0, 0, 320, 180)
    with pytest.raises(ValueError):
        crop_of([700, 0, 800, 100], W, H)
    assert when(first=0, last=1, every=.25, dur=2) == [0, .25, .5, .75, 1]
    with Source(p) as s:
        im = look([s], [.2], crop=[260, 140, 380, 220], width=600)
        assert im.width == 600 and np.abs(np.asarray(im)[300, 100].astype(int) - (40, 90, 250)).max() < 12
        assert look([s, s], [.1, .3], width=800).height > 400


def browser():
    pytest.importorskip('playwright')
    try:
        from motiontrack.eyes.source import Browser
        Browser().close()
    except Exception as e:
        pytest.skip(str(e).splitlines()[0])


def test_any_page_becomes_a_film(tmp_path):
    browser()
    from motiontrack.film.make import make
    (tmp_path / 'p.html').write_text('''<!doctype html><style>body{margin:0;background:#101014}#a{position:absolute;left:0;top:100px;width:80px;height:80px;background:#fff;animation:m 1s linear both}
    @keyframes m{to{transform:translateX(480px)}}</style><div id=a></div><script>window.FILM={w:640,h:360,fps:30,dur:1.2}</script>''', encoding='utf-8')
    (tmp_path / 'p.sound.py').write_text('import motiontrack.film.sound as s\ndef make(film):\n    t = s.Track(film["dur"])\n    t.add(.5, s.kick(), .5)\n    return t.x\n', encoding='utf-8')
    text, _ = make(tmp_path / 'p.html', tmp_path / 'p.mp4')
    assert '640x360' in text and 'No sound' not in text, text
    with Source(tmp_path / 'p.mp4') as v:
        assert (v.w, v.h, round(v.fps)) == (640, 360, 30) and v.has_sound
        f = v.at([.5])[0].astype(int)
    row = f[140, :, 0]
    x = np.flatnonzero(row > 128)
    assert abs(x.mean() - (39.5 + 240)) < 10, x.mean()                  # where it is half a second in
    assert np.abs(np.diff(row)).max() < 200                             # and smeared, because it is fast


def test_page_faults_are_found_and_named(tmp_path):
    browser()
    from motiontrack.film.make import make, only_sound
    from motiontrack.film.sound import SR
    p = tmp_path / 'q.html'
    p.write_text('''<body style="margin:0;font:60px Arial;white-space:nowrap"><h1 style="position:absolute;left:20px;top:20px;margin:0;font-size:60px">Hello there</h1><p style="position:absolute;left:150px;top:36px;margin:0">another line</p>
    <div style="position:absolute;left:500px;top:240px">cut off here</div><div style="position:absolute;left:20px;top:200px">under a box</div><i style="position:absolute;left:100px;top:180px;width:90px;height:90px;background:red"></i><div style="position:absolute;left:20px;top:290px">quite fine</div>
    <script>window.FILM={w:640,h:360,fps:30,dur:.8}</script>''', encoding='utf-8')
    text, _ = make(p, tmp_path / 'q.mp4', draft=True)
    L = {x.split(':')[0].split(' still and ')[1]: x for x in text.split('\n') if x.startswith('Text that')}
    assert 'Hello there / another line' in L['runs into other text'] and 'cut off here' in L['cut off by the frame'] and 'under a box' in L['partly covered'] and 'quite fine' not in text, text
    song = tmp_path / 'q.sound.py'
    song.write_text('import motiontrack.film.sound as s\ndef make(f):\n    return s.kick() * s.clap()\n', encoding='utf-8')
    with pytest.raises(RuntimeError, match=r'q\.sound\.py:3: return s\.kick'):
        make(p, tmp_path / 'q.mp4', draft=True)
    song.write_text('import motiontrack.film.sound as s\ndef make(f):\n    t = s.Track(2)\n    t.add(.3, s.both(s.kick(), s.clap()), .5)\n    return t.x\n', encoding='utf-8')
    before = Source(tmp_path / 'q.mp4').at([.5])[0]
    only_sound(p, tmp_path / 'q.mp4')                                   # new sound, same picture
    with Source(tmp_path / 'q.mp4') as v:
        assert v.has_sound and np.array_equal(v.at([.5])[0], before) and abs(int(np.argmax(np.abs(v.sound()[:, 0]) > .05)) / SR - .3) < .05


def test_a_page_film_is_every_frame_in_its_place(tmp_path):
    """Several helpers draw it in pieces: the joined film has to show frame k at time k, whoever drew it."""
    browser()
    (tmp_path / 'r.html').write_text('''<body style="margin:0;background:#000"><canvas id=c width=640 height=360></canvas><script>window.FILM={w:640,h:360,fps:60,dur:4};
    const g=c.getContext('2d');function f(t){const k=Math.round(t*60/1000);g.fillStyle='#000';g.fillRect(0,0,640,360);g.fillStyle='#fff';for(let b=0;b<8;b++)if(k>>b&1)g.fillRect(b*80,0,80,360);requestAnimationFrame(f)}requestAnimationFrame(f)</script>''', encoding='utf-8')
    with Source(tmp_path / 'r.html') as s:
        s.video(tmp_path / 'r.mp4', blur=0)
        s.again()
    with Source(tmp_path / 'r.mp4') as v:
        t, V = v.all(320)
    k = ((V[:, 90, 20::40, 0] > 128) * (1 << np.arange(8))).sum(1)
    assert len(k) == 240 and np.abs(np.diff(k)).max() == 1 and np.abs(k - np.arange(240)).max() <= 1, k


def test_a_hard_cut_stays_hard(tmp_path):
    browser()
    (tmp_path / 'cut.js').write_text("window.FILM={w:64,h:36,fps:30,dur:1,cuts:[.51],draw(t,S){S.bg(t<.51?'#ff0000':'#0000ff')}}", encoding='utf-8')
    with Source(tmp_path / 'cut.js') as s:
        a = np.stack([s.at([i / 30], 64)[0][18, 30] for i in range(12, 19)]).astype(int)
    assert all(min(p[0], p[2]) < 5 and max(p[0], p[2]) > 250 for p in a), a


def test_own_shader_shape_and_finish(tmp_path):
    browser()
    (tmp_path / 'f.js').write_text('''window.FILM={w:320,h:180,fps:30,dur:1,post:'vec3 post(vec3 c, vec2 uv){ return uv.x>.5 ? c : vec3(0.,0.,1.); }',
    draw(t,S){ S.bg('#000'); S.shader('vec4 paint(vec2 p, vec2 uv){ return vec4(tone*uv.y,1.); }',{u:{tone:[1,0,0]}}); S.live('c',40,40,(g,w,h)=>{g.fillStyle='#0f0';g.fillRect(0,0,w,h)},{x:280,y:30});
      S.glass({sdf:'length(p)-.8',x:220,y:120,s:40,t}); }}''', encoding='utf-8')
    with Source(tmp_path / 'f.js') as s:
        a = s.at([.5])[0].astype(int)
        assert not s.errors, s.errors
    assert a[90, 40, 2] > 240 and a[90, 40, 0] < 10                    # the finishing pass
    assert a[170, 170, 0] > 220 and a[8, 170, 0] < 30                  # the shader, y down
    assert a[30, 280, 1] > 240                                         # the canvas
    (tmp_path / 'g.js').write_text("window.FILM={w:64,h:36,fps:30,dur:1,draw(t,S){S.bg('#ff0000')}}", encoding='utf-8')
    with Source(tmp_path / 'g.js') as s:
        assert s.at([0])[0][9, 9, 0] > 250
        (tmp_path / 'g.js').write_text("window.FILM={w:64,h:36,fps:30,dur:2,draw(t,S){S.bg('#0000ff')}}", encoding='utf-8')
        s.again()                                                       # changed on disk: read anew, not remembered
        assert s.at([0])[0][9, 9, 2] > 250 and s.dur == 2
    (tmp_path / 'bad.js').write_text("window.FILM={dur:1,draw(t,S){\n  S.text(oops, {size: 20});\n}}", encoding='utf-8')
    with pytest.raises(RuntimeError, match=r'oops.*bad\.js:2'):
        Source(tmp_path / 'bad.js')
