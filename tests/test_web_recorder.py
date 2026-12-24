"""Contract tests for the P6 website recorder against docs/CAPTURE_BUNDLE.md (P2).

Tests:
  1. Deterministic capture & replay (zero pixel difference across two runs).
  2. Known motion timeline (element positions within 0.01 px, uniform stepped timeline_ms).
  3. Smooth-scroll site (Lenis-style wheel-driven inertia scroll responds to real wheel events).
  4. Replay with JS override swaps animation behavior cleanly.
"""
import json
import os
import re
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from motiontrack.web import recorder
from motiontrack.web.recorder import record_page, replay_bundle


def _read_jsonl(path):
    rows = []
    with open(path, 'r', encoding='utf-8') as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _find_el(row, eid):
    for e in row['elements']:
        if e['id'] == eid:
            return e
    raise KeyError(f'Element {eid!r} not found in frame {row["frame"]}')


def test_deterministic_capture(tmp_path):
    """P2 Test 1: Recording the same page twice with the same inputs gives zero pixel difference."""
    html = tmp_path / 'det.html'
    html.write_text("""<!doctype html>
<html>
<head>
<style>
  body { margin: 0; background: #18181b; overflow: hidden; }
  @keyframes drift { from { transform: translate(0px, 0px); } to { transform: translate(180px, 60px); } }
  #css-box {
    position: absolute; left: 40px; top: 40px; width: 64px; height: 64px;
    background: #38bdf8; animation: drift 0.5s linear forwards;
  }
  #raf-box {
    position: absolute; left: 40px; top: 160px; width: 64px; height: 64px;
    background: #f43f5e;
  }
</style>
</head>
<body>
  <div id="css-box"></div>
  <div id="raf-box"></div>
  <script>
    const jitter = Math.floor(Math.random() * 50);
    let hoverCount = 0;
    window.addEventListener('pointermove', () => { hoverCount++; });
    function tick() {
      const t = performance.now() / 1000.0;
      const x = 40 + jitter + t * 200 + hoverCount * 3;
      document.getElementById('raf-box').style.left = x + 'px';
      requestAnimationFrame(tick);
    }
    requestAnimationFrame(tick);
  </script>
</body>
</html>
""", encoding='utf-8')

    inputs = [
        {'frame': 0, 'type': 'pointermove', 'x': 100, 'y': 100},
        {'frame': 3, 'type': 'pointermove', 'x': 150, 'y': 120},
        {'frame': 6, 'type': 'pointermove', 'x': 200, 'y': 140},
    ]

    url = html.as_uri()
    out_a = tmp_path / 'run_a'
    out_b = tmp_path / 'run_b'

    record_page(url, out_a, fps=60, frame_count=15, viewport=(480, 300), inputs=inputs, random_seed=42)
    replay_bundle(out_a, out_b)

    manifest = json.loads((out_a / 'manifest.json').read_text(encoding='utf-8'))
    assert manifest['bundle_version'] == 1
    assert manifest['clock']['mode'] == 'virtual'
    assert manifest['clock']['frame_count'] == 15
    assert manifest['frames']['lossless'] is True
    assert manifest['frame_size_px'] == [480, 300]

    for i in range(15):
        img_a = cv2.imread(str(out_a / 'frames' / f'{i:06d}.png'), cv2.IMREAD_UNCHANGED)
        img_b = cv2.imread(str(out_b / 'frames' / f'{i:06d}.png'), cv2.IMREAD_UNCHANGED)
        assert img_a is not None and img_b is not None
        assert img_a.shape == (300, 480, 3)
        diff = int(np.abs(img_a.astype(np.int16) - img_b.astype(np.int16)).max())
        assert diff == 0, f'Frame {i} differed by max {diff} levels across deterministic runs'


def test_known_motion_accuracy(tmp_path):
    """P2 Test 2: Known analytical timeline matches hints.jsonl within 0.01 px and steps timeline_ms uniformly."""
    html = tmp_path / 'known_motion.html'
    # Analytical ease-in-out cubic driven by performance.now() (the same clock GSAP's ticker uses):
    # x(t) = 20 + 300 * easeInOutCubic(clamp(t / 500ms, 0, 1))
    html.write_text("""<!doctype html>
<html>
<head>
<style>
  body { margin: 0; background: #ffffff; }
  #mover {
    position: absolute; left: 0px; top: 80px; width: 40px; height: 40px;
    background: #10b981; will-change: transform;
  }
</style>
</head>
<body>
  <div id="mover"></div>
  <script>
    const el = document.getElementById('mover');
    function easeInOutCubic(p) {
      return p < 0.5 ? 4 * p * p * p : 1 - Math.pow(-2 * p + 2, 3) / 2;
    }
    function update() {
      const p = Math.min(1, Math.max(0, performance.now() / 500.0));
      const x = 20.0 + 300.0 * easeInOutCubic(p);
      el.style.transform = `translate3d(${x}px, 0px, 0px)`;
      requestAnimationFrame(update);
    }
    requestAnimationFrame(update);
  </script>
</body>
</html>
""", encoding='utf-8')

    fps = 60
    n_frames = 31  # 0..500 ms inclusive
    out_dir = tmp_path / 'known'
    record_page(html.as_uri(), out_dir, fps=fps, frame_count=n_frames, viewport=(480, 240))

    hints = _read_jsonl(out_dir / 'hints.jsonl')
    assert len(hints) == n_frames

    tl0 = hints[0]['timeline_ms']
    assert tl0 is not None

    dt = 1000.0 / fps
    for i, row in enumerate(hints):
        expected_t = i * dt
        assert abs(row['clock_ms'] - expected_t) < 1e-9
        # Chromium moves document.timeline.currentTime by up to 0.1 ms when not crossOriginIsolated, and this is the difference of two such times
        assert abs((row['timeline_ms'] - tl0) - expected_t) <= 0.2, (
            f'Frame {i}: timeline_ms delta {row["timeline_ms"] - tl0:.3f} vs expected {expected_t:.3f}'
        )

        # Compare element X position against analytical easeInOutCubic
        p = min(1.0, max(0.0, expected_t / 500.0))
        eased = 4 * p ** 3 if p < 0.5 else 1.0 - ((-2 * p + 2) ** 3) / 2.0
        expected_x = 20.0 + 300.0 * eased
        el = _find_el(row, '#mover')
        actual_x = el['rect'][0]
        assert abs(actual_x - expected_x) <= 0.01, (
            f'Frame {i}: actual_x={actual_x:.5f} vs expected_x={expected_x:.5f}'
        )


def test_smooth_scroll_wheel(tmp_path):
    """P2 Test 3: Lenis-style wheel-driven smooth-scroll page scrolls when driven by wheel events."""
    html = tmp_path / 'lenis_like.html'
    html.write_text("""<!doctype html>
<html>
<head>
<style>
  html, body { margin: 0; height: 100%; overflow: hidden; background: #0f172a; }
  #content { position: relative; will-change: transform; height: 1000px; }
  #hero { position: absolute; left: 40px; top: 220px; width: 200px; height: 60px; background: #6366f1; }
</style>
</head>
<body>
  <div id="content">
    <div id="hero">Hero</div>
  </div>
  <script>
    // Lenis-style smooth scroll: responds ONLY to real wheel events, never window.scrollTo
    let targetY = 0;
    let currentY = 0;
    window.addEventListener('wheel', (e) => {
      e.preventDefault();
      targetY = Math.max(0, targetY + e.deltaY);
    }, { passive: false });

    function raf() {
      currentY += (targetY - currentY) * 0.2;
      document.getElementById('content').style.transform = `translate3d(0px, ${-currentY}px, 0px)`;
      requestAnimationFrame(raf);
    }
    requestAnimationFrame(raf);
  </script>
</body>
</html>
""", encoding='utf-8')

    # Send 5 real wheel events (40 px each = 200 px total target scroll)
    inputs = [
        {'frame': f, 'type': 'wheel', 'x': 240, 'y': 150, 'deltaX': 0, 'deltaY': 40, 'deltaMode': 0}
        for f in (2, 4, 6, 8, 10)
    ]

    out_dir = tmp_path / 'smooth_scroll'
    record_page(html.as_uri(), out_dir, fps=60, frame_count=30, viewport=(480, 300), inputs=inputs)

    hints = _read_jsonl(out_dir / 'hints.jsonl')
    ys = [_find_el(row, '#hero')['rect'][1] for row in hints]

    # Before wheel events (frames 0..2), hero stays at y = 220
    assert abs(ys[0] - 220.0) < 0.01
    assert abs(ys[2] - 220.0) < 0.01
    # After wheel events, hero scrolls smoothly upward (smaller y) monotonically toward y = 20
    assert ys[10] < ys[4] < ys[2]
    assert ys[-1] < 40.0, f'Expected smooth scroll to move hero near y=20, got final y={ys[-1]:.2f}'


def test_replay_with_override(tmp_path):
    """Verify replay_bundle applies an override script cleanly."""
    html = tmp_path / 'orig.html'
    html.write_text("""<!doctype html>
<html><body style="margin:0;background:#000">
<div id="box" style="width:100px;height:100px;background:#ff0000"></div>
</body></html>
""", encoding='utf-8')

    override_js = tmp_path / 'override.js'
    override_js.write_text("document.getElementById('box').style.background = '#00ff00';", encoding='utf-8')

    orig_dir = tmp_path / 'orig'
    rep_dir = tmp_path / 'replayed'
    record_page(html.as_uri(), orig_dir, fps=60, frame_count=3, viewport=(200, 200))
    replay_bundle(orig_dir, rep_dir, override={'kind': 'script', 'path': str(override_js)})

    img_orig = cv2.imread(str(orig_dir / 'frames' / '000000.png'))
    img_rep = cv2.imread(str(rep_dir / 'frames' / '000000.png'))
    # BGR: original is red (0, 0, 255), overridden is green (0, 255, 0)
    assert tuple(img_orig[50, 50]) == (0, 0, 255)
    assert tuple(img_rep[50, 50]) == (0, 255, 0)


def test_paused_animations_wait_for_the_page(tmp_path):
    """An animation the page created but has not started must stand still; play, reverse and speed must be respected."""
    page = tmp_path / 'p.html'
    page.write_text('''<body style="margin:0"><div id="a" style="width:10px;height:10px"></div><div id="b" style="width:10px;height:10px"></div><script>
      const go = id => document.getElementById(id).animate([{ transform: 'translateX(0px)' }, { transform: 'translateX(100px)' }], { duration: 500, fill: 'both' });
      const a = go('a'), b = go('b'); a.pause(); let n = 0;
      const tick = () => { n++; if (n === 10) a.play(); if (n === 30) { a.playbackRate = -1; a.play(); } requestAnimationFrame(tick); }; requestAnimationFrame(tick);
    </script></body>''', encoding='utf-8')
    record_page(page.as_uri(), str(tmp_path / 'out'), fps=20, frame_count=45, viewport=(200, 100), collect_hints=False, watch=True)
    frames = json.loads((tmp_path / 'out' / 'watch.json').read_text(encoding='utf-8'))
    x = {'a': [], 'b': []}
    for f in frames['frames']:
        top = {v[1]: v[0] for v in f['box'].values() if v[2] == 10}
        x['a'].append(top[0]); x['b'].append(top[10])
    assert x['b'][:12] == [0, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 100]
    k = next(i for i, v in enumerate(x['a']) if v)
    assert 6 <= k <= 12 and x['a'][k - 1:k + 10] == [0, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100]
    back = next(i for i in range(k + 10, 45) if x['a'][i] < 100)
    assert back - k >= 17 and x['a'][back:back + 10] == [90, 80, 70, 60, 50, 40, 30, 20, 10, 0]


def test_replay_survives_redirect_loops(tmp_path):
    """example.com -> www -> back -> www: the replay must start where the page ended up, not bounce forever."""
    from motiontrack.web.recorder import _landed, _unlooped
    def entry(url, status, to=''):
        return {'request': {'method': 'GET', 'url': url}, 'response': {'status': status, 'redirectURL': to}}
    a, w = 'https://example.com/', 'https://www.example.com/'
    har = tmp_path / 'capture.har'
    har.write_text(json.dumps({'log': {'entries': [entry(a, 308, w), entry(w, 307, a), entry(a, 308, w), entry(w, 200), entry(w + 'x.css', 304)]}}), encoding='utf-8')
    assert _landed(str(har), a) == w and _landed(str(har), w) == w and _landed(str(har), 'https://other.com/') == 'https://other.com/'
    left = json.loads(Path(_unlooped(str(har), str(tmp_path))).read_text(encoding='utf-8'))['log']['entries']
    assert [(e['request']['url'], e['response']['status']) for e in left] == [(a, 308), (a, 308), (w, 200), (w + 'x.css', 304)]


TIMERS = """<!doctype html><html><body style="margin:0;background:#000"><div id=box style="width:100px;height:100px;background:#000"></div><script>
const log = window.log = [], say = w => log.push([w, performance.now(), Date.now() % 1000]);
let n = 0; setInterval(() => { const e = document.createElement('div'); e.style.cssText = 'width:100px;height:100px;background:' + (++n % 2 ? '#fff' : '#f00'); box.replaceChildren(e); say('swap'); }, 200);
setTimeout(() => say('b'), 50); setTimeout(() => { say('a'); Promise.resolve().then(() => say('after a')); }, 50); setTimeout(() => say('first'), 40);
clearTimeout(setTimeout(() => say('never'), 60)); setTimeout((x, y) => say(x + y), 70, 'argu', 'ments'); setTimeout("say('text')", 80);
setTimeout(() => say('at once'), 0);
let k = 0; const chain = () => { if (++k < 9) setTimeout(chain, 30); else say('chain'); }; setTimeout(chain, 30);
let z = 0; (function spin() { z++; setTimeout(spin, 0); })();
let c = 0; const i = setInterval(() => { if (++c === 3) { clearInterval(i); say('stopped'); } }, 100);
(function draw() { document.body.dataset.log = JSON.stringify([log, z]); requestAnimationFrame(draw); })();
</script></body></html>"""


def test_timers_follow_the_frame_clock(tmp_path):
    """A picture takes longer to make than it lasts, so timers in real time go off at the wrong frame, and not the same one twice."""
    html = tmp_path / 'timers.html'
    html.write_text(TIMERS, encoding='utf-8')
    swaps, notes = [], []
    for run in ('a', 'b'):
        out = tmp_path / run
        record_page(html.as_uri(), str(out), fps=30, frame_count=40, viewport=(200, 200), watch=True)
        rgb = [cv2.imread(str(out / 'frames' / f'{i:06d}.png'))[50, 50].tolist() for i in range(40)]
        swaps.append([i for i in range(1, 40) if rgb[i] != rgb[i - 1]])
        W = json.loads((out / 'watch.json').read_text(encoding='utf-8'))
        seen = [max(map(int, f['box'])) for f in W['frames']]              # the newest element our notes know of
        notes.append([i for i in range(1, 40) if seen[i] != seen[i - 1]])
        log, z = json.loads(re.search(r'data-log="([^"]*)"', (out / 'still.html').read_text(encoding='utf-8'))[1].replace('&quot;', '"'))
        at = {w: (t, d) for w, t, d in reversed(log)}
        assert [w for w, _, _ in log if w in ('first', 'a', 'after a', 'b', 'arguments', 'text', 'never')] == ['first', 'b', 'a', 'after a', 'arguments', 'text']
        assert at['at once'][0] == 0 and at['first'] == (40, 40) and at['b'] == (50, 50) and at['text'][0] == 80
        assert at['chain'][0] == 270 and at['stopped'][0] == 300 and [t for w, t, _ in log if w == 'swap'] == [200, 400, 600, 800, 1000, 1200]
        assert 200 < z < 2000                                             # a page that keeps calling itself does not hold us up
    assert swaps[0] == swaps[1] == [6, 12, 18, 24, 30, 36]
    assert notes[0] == notes[1] == swaps[0]


TASKS = """<!doctype html><body><div id=z></div><script>
const log = [], put = (w, v) => { log.push([w, Math.round(performance.now()), v]); z.dataset.log = JSON.stringify(log); }, stop = new AbortController(), late = new AbortController();
scheduler.postTask(() => { put('ran'); return 7; }, { delay: 250 }).then(v => put('answer', v));
scheduler.postTask(() => { put('throws'); throw new Error('no'); }, { delay: 300, priority: 'background' }).catch(e => put('caught', e.message));
scheduler.postTask(() => put('never'), { delay: 200, signal: stop.signal }).catch(e => put('stopped', e.name));
scheduler.postTask(() => put('with a signal'), { delay: 120, signal: late.signal }).then(() => late.abort());
setTimeout(() => stop.abort(), 100); setTimeout(() => put('timer'), 249);
scheduler.postTask(() => put('at once'));
</script></body>"""


def test_tasks_that_wait_follow_the_frame_clock(tmp_path):
    html, got = tmp_path / 'tasks.html', []
    html.write_text(TASKS, encoding='utf-8')
    for run in ('a', 'b'):
        record_page(html.as_uri(), str(tmp_path / run), fps=30, frame_count=12, viewport=(200, 200), watch=True)
        got.append(json.loads(re.search(r'data-log="([^"]*)"', (tmp_path / run / 'still.html').read_text(encoding='utf-8'))[1].replace('&quot;', '"')))
    assert got[0] == got[1] == [['at once', 0, None], ['stopped', 100, 'AbortError'], ['with a signal', 120, None], ['timer', 249, None],
                                ['ran', 250, None], ['answer', 250, 7], ['throws', 300, None], ['caught', 300, 'no']]


LATE = """<!doctype html><html><head><style>
div { position:absolute; width:50px; height:50px; background:#000 } @keyframes up { 0% { transform:translateY(20%) } }
#pad { left:100px; top:40px; height:40px; padding:30px 0; transform-box:content-box; background:#00f; animation:up 1s linear both }
</style></head><body style="margin:0;background:#000"><div id=task></div><div id=size style="left:50px"></div><div id=pad></div><div id=grow style="top:100px;width:10px"></div><script>
const after = new MessageChannel(); let n = 0;
after.port1.onmessage = e => { if (e.data === 'last') document.body.append(Object.assign(document.createElement('div'), { id: 'unseen' })); else task.style.background = '#fff'; };
new ResizeObserver(() => { if (n >= 7) size.style.background = '#fff'; }).observe(grow);
(function draw() { n++; if (n === 5) after.port2.postMessage(0); if (n === 7) grow.style.width = '20px'; if (n >= 19) after.port2.postMessage('last'); requestAnimationFrame(draw); })();
</script></body></html>"""


def test_the_notes_tell_what_the_picture_shows(tmp_path):
    """Changes a page makes right after a picture belong to the next one, those it makes while the page is laid out to this one,
    and a move in percent of the content box is noted as far as it is drawn."""
    html, out = tmp_path / 'late.html', tmp_path / 'out'
    html.write_text(LATE, encoding='utf-8')
    record_page(html.as_uri(), str(out), fps=20, frame_count=20, viewport=(200, 200), collect_hints=False, watch=True)
    pics = [cv2.imread(str(out / 'frames' / f'{i:06d}.png')) for i in range(20)]
    W = json.loads((out / 'watch.json').read_text(encoding='utf-8'))
    still = (out / 'still.html').read_text(encoding='utf-8')
    num = lambda el: int(re.search(rf'<div id="{el}"[^>]*data-mk="(\d+)"', still)[1])
    turned = lambda el: [i for i, f in enumerate(W['frames']) for c in f['ch'] if c[:2] == [num(el), 'background-color']]
    white = lambda x: next(i for i, p in enumerate(pics) if p[25, x, 1] > 200)
    assert turned('task') == [white(25)] and turned('size') == [white(75)]
    y = {i: float(c[2].rstrip(')').split(',')[-1]) for i, f in enumerate(W['frames']) for c in f['ch'] if c[:2] == [num('pad'), 'transform']}
    top = [int(np.argmax(p[:, 125, 0] > 100)) for p in pics]                # its upper edge in the picture; it rests at 40
    assert len(y) >= 15 and all(abs(40 + v - top[i]) <= 1 for i, v in y.items()) and max(y.values()) > 7
    made = re.findall(r'<div id="unseen"[^>]*>', still)
    assert made and all('data-mk' in e for e in made)                        # the one made after the last picture is left out


def test_two_scroll_notches_in_one_frame_do_not_stop_the_browser(tmp_path, monkeypatch):
    """Chromium waited for more scrolling until our frame time, which lies decades ahead of its own clock."""
    monkeypatch.setattr(recorder, 'STUCK_S', 15)
    html = tmp_path / 'long.html'
    html.write_text("<!doctype html><body style='margin:0;height:9000px;background:linear-gradient(#000,#fff)'></body>", encoding='utf-8')
    wheel = lambda f: dict(frame=f, type='wheel', x=100, y=100, deltaX=0, deltaY=100)
    record_page(html.as_uri(), str(tmp_path / 'out'), fps=30, frame_count=16, viewport=(200, 200), inputs=[wheel(5), wheel(5), wheel(6), wheel(9)], watch=True, collect_hints=False)
    frames = json.loads((tmp_path / 'out' / 'watch.json').read_text(encoding='utf-8'))['frames']
    assert frames[-1]['scroll'] == [0, 400]
    # Playwright's own list is still there: Chromium obeys only the last one it is given
    assert recorder._features_off[-1] == 'WaitForLateScrollEvents' and 'PaintHolding' in recorder._features_off[0].split(',')


WORKER = """<!doctype html><body style="margin:0"><canvas id=c width=100 height=100></canvas><script>
const src = `onmessage = e => { const x = e.data.getContext('2d'); let n = 0; (function draw() { x.fillStyle = n % 2 ? '#f00' : '#00f'; x.fillRect(0, 0, 100, 100); if (++n < 8) requestAnimationFrame(draw); })(); }`;
const o = c.transferControlToOffscreen(); new Worker(URL.createObjectURL(new Blob([src]))).postMessage(o, [o]);
</script></body>"""


def test_a_worker_that_stops_drawing_does_not_stop_the_browser(tmp_path, monkeypatch):
    monkeypatch.setattr(recorder, 'STUCK_S', 15)
    html = tmp_path / 'worker.html'
    html.write_text(WORKER, encoding='utf-8')
    record_page(html.as_uri(), str(tmp_path / 'out'), fps=30, frame_count=20, viewport=(200, 200), collect_hints=False)
    assert len(list((tmp_path / 'out' / 'frames').glob('*.png'))) == 20
