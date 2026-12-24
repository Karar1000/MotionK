"""Frozen-clock Playwright + CDP website recorder and replay engine (P6).

Writes and replays Capture Bundle v1 as specified in docs/CAPTURE_BUNDLE.md:
  bundle_dir/
    manifest.json
    frames/000000.png, 000001.png, ...
    inputs.jsonl
    hints.jsonl
    replay.json
    freeze-clock-and-seed.js
    capture.har  (for http/https URLs)

CLI usage:
    python -m motiontrack.web.recorder record <url> <out_dir> --fps 60 --frames 120
    python -m motiontrack.web.recorder replay <bundle_dir> <out_dir> [--override path.js]
"""
import argparse
import asyncio
import base64
import contextlib
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urljoin

from playwright.async_api import TimeoutError as PlaywrightTimeout
from playwright.async_api import async_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
CLOCK_JS_PATH = os.path.join(HERE, 'clock.js')

# Deterministic high monotonic base for CDP HeadlessExperimental.beginFrame (ms).
# Must exceed Chromium's internal TimeTicks::Now() so frameTimeTicks is never clamped.
_BEGIN_FRAME_BASE_TICKS_MS = 2_000_000_000_000.0

_CHROMIUM_ARGS = [
    '--enable-begin-frame-control',
    '--run-all-compositor-stages-before-draw',
    '--disable-new-content-rendering-timeout',
    '--deterministic-mode',
    '--disable-gpu-vsync',
    '--font-render-hinting=none',
    '--disable-background-timer-throttling',
]

# Canvases are normally drawn without the graphics card: slower, but the same on every computer. Some sites refuse to run like
# that, and heavy scenes are faster with it. Tried on Windows only.
_GPU_ARGS = ['--use-angle=' + {'win32': 'd3d11', 'darwin': 'metal'}.get(sys.platform, 'default'), '--ignore-gpu-blocklist', '--enable-gpu']


def use_gpu(gpu=None):
    """Asked for in the call, or for everything with MOTIONK_GPU=1."""
    return os.environ.get('MOTIONK_GPU') == '1' if gpu is None else bool(gpu)


# While a page scrolls, Chromium holds a frame back until a third of it has passed, in case another scroll event comes late.
# Our frames lie some 60 years ahead of its real clock (see above), so it waits that long: the picture never comes.
_NO_WAITING = 'WaitForLateScrollEvents'
_features_off = []


async def _launch(p, args):
    """Start Chromium without that wait. Of two --disable-features it obeys only the last, so ours has to repeat
    Playwright's own list, which is read from a browser that Playwright started."""
    if not _features_off:
        b = await p.chromium.launch(headless=True)
        line = (await (await b.new_browser_cdp_session()).send('SystemInfo.getInfo')).get('commandLine', '')
        await b.close()
        _features_off.extend([v for v in re.findall(r'--disable-features=([^\s"]+)', line)[-1:]] + [_NO_WAITING])
    return await p.chromium.launch(headless=True, args=args + ['--disable-features=' + ','.join(_features_off)])


# A worker that draws a canvas gets every frame and has to answer it. In the frame after its last requestAnimationFrame
# (vercel.com stops drawing what is scrolled away) nobody answers, and Chromium waits for ever. So each worker goes on asking.
_KEEP_ASKING = '() => { if (self.requestAnimationFrame) (function next() { requestAnimationFrame(next); })(); }'


async def _keep_asking(worker):
    with contextlib.suppress(Exception):             # it is gone already, or has no frames to ask for
        await worker.evaluate(_KEEP_ASKING)


# Longest wait for one frame, for a page that never lets go.
STUCK_S = 60

_HINTS_JS = r"""
() => {
  function domId(el) {
    if (el.dataset && el.dataset.motionkId) return el.dataset.motionkId;
    if (el.id) return '#' + el.id;
    const parts = [];
    let cur = el;
    while (cur && cur.nodeType === 1 && cur !== document.body && cur !== document.documentElement) {
      let tag = cur.tagName.toLowerCase();
      if (cur.id) {
        parts.unshift('#' + cur.id);
        break;
      }
      let idx = 1;
      let sib = cur.previousElementSibling;
      while (sib) {
        if (sib.tagName === cur.tagName) idx++;
        sib = sib.previousElementSibling;
      }
      parts.unshift(tag + ':nth-of-type(' + idx + ')');
      cur = cur.parentElement;
    }
    return parts.join('>');
  }

  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const elements = [];
  const all = document.body ? document.body.querySelectorAll('*') : [];
  for (const el of all) {
    const tag = el.tagName.toLowerCase();
    if (tag === 'script' || tag === 'style' || tag === 'noscript' || tag === 'link' || tag === 'meta') continue;
    const st = getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden') continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) continue;
    if (r.right < -2 || r.bottom < -2 || r.left > vw + 2 || r.top > vh + 2) continue;
    let text = '';
    if (el.childElementCount === 0 && el.textContent) {
      text = el.textContent.trim().slice(0, 80);
    }
    elements.push({
      id: domId(el),
      tag: tag,
      text: text,
      rect: [r.left, r.top, r.width, r.height],
      transform: st.transform,
      opacity: parseFloat(st.opacity),
      clip_path: st.clipPath,
      filter: st.filter,
    });
  }
  return {
    timeline_ms: document.timeline ? Number(document.timeline.currentTime) : null,
    scroll: [window.scrollX || 0, window.scrollY || 0],
    elements: elements,
  };
}
"""

_DISABLE_ANIMATIONS_JS = r"""
() => {
  const style = document.createElement('style');
  style.id = '__motionk_disable_anim';
  style.textContent = '*, *::before, *::after { animation: none !important; transition: none !important; }';
  (document.head || document.documentElement).appendChild(style);
  for (const a of document.getAnimations()) {
    try { a.cancel(); } catch (_) {}
  }
}
"""


def _git_commit_short():
    try:
        out = subprocess.check_output(
            ['git', 'rev-parse', '--short', 'HEAD'],
            cwd=HERE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        return out.strip()
    except Exception:
        return 'unknown'


def _parse_iso_ms(iso_str):
    s = iso_str.replace('Z', '+00:00')
    dt = datetime.datetime.fromisoformat(s)
    return int(dt.timestamp() * 1000)


def _load_inputs(inputs):
    """Accept a list of event dicts or a path to an inputs.jsonl file."""
    if inputs is None:
        return []
    if isinstance(inputs, (str, os.PathLike)):
        events = []
        with open(inputs, 'r', encoding='utf-8') as fh:
            for line in fh:
                line = line.strip()
                if line:
                    events.append(json.loads(line))
        return events
    return [dict(e) for e in inputs]


def _schedule_input(cdp, ev):
    """Schedule a single Capture Bundle v1 input event via raw CDP Input domain.

    Returns an asyncio.Task so wheel/pointer events that wait for the next compositor
    beginFrame do not deadlock under --enable-begin-frame-control.
    """
    typ = ev['type']
    if typ == 'pointermove':
        coro = cdp.send('Input.dispatchMouseEvent', {
            'type': 'mouseMoved',
            'x': float(ev['x']),
            'y': float(ev['y']),
            'pointerType': ev.get('pointerType', 'mouse'),
        })
    elif typ == 'wheel':
        coro = cdp.send('Input.dispatchMouseEvent', {
            'type': 'mouseWheel',
            'x': float(ev.get('x', 0)),
            'y': float(ev.get('y', 0)),
            'deltaX': float(ev.get('deltaX', 0)),
            'deltaY': float(ev.get('deltaY', 0)),
        })
    elif typ in ('pointerdown', 'pointerup'):
        btn_map = {0: 'left', 1: 'middle', 2: 'right'}
        btn = btn_map.get(ev.get('button', 0), 'left')
        coro = cdp.send('Input.dispatchMouseEvent', {
            'type': 'mousePressed' if typ == 'pointerdown' else 'mouseReleased',
            'x': float(ev['x']),
            'y': float(ev['y']),
            'button': btn,
            'clickCount': int(ev.get('clickCount', 1)),
            'pointerType': ev.get('pointerType', 'mouse'),
        })
    elif typ in ('keydown', 'keyup'):
        coro = cdp.send('Input.dispatchKeyEvent', {
            'type': 'keyDown' if typ == 'keydown' else 'keyUp',
            'key': ev.get('key', ''),
            'code': ev.get('code', ''),
        })
    else:
        raise ValueError(f'Unsupported input event type: {typ!r}')
    return asyncio.create_task(coro)


class _Gate:
    """A site that waits behind a button ("Enter") is waited for, entered once, and its recording starts over from there:
    the events asked for come after it, and as many frames. `say` is the text on the button, or 'auto'."""
    LOOK, CALM = 3, 3                                     # look every so many frames; press when it was there that often, in one place

    def __init__(self, say, frames, size):
        self.say, self.limit, self.size = say, frames, size
        self.seen, self.entered, self.waits, self.origin = [], None, None, 0

    async def frame(self, page, i):
        """The events that belong to the way in, by frame, or None."""
        if not self.say or self.entered or i % self.LOOK or i >= self.limit:
            return None
        g = await page.evaluate('say => window.__motionkWatch.gate(say)', None if self.say == 'auto' else self.say)
        self.waits = g and g['text']
        near = lambda a, b: a['text'] == b['text'] and abs(a['x'] - b['x']) < 2 and abs(a['y'] - b['y']) < 2
        self.seen = (self.seen if self.seen and g and near(self.seen[-1], g) else []) + ([g] if g else [])
        if len(self.seen) < self.CALM or not g['press']:
            return None
        at = dict(x=round(g['x']), y=round(g['y']))
        self.entered, self.waits, self.origin = dict(text=g['text'], frame=i + 6), None, i + 6
        return {i: [dict(type='pointermove', **at)], i + 3: [dict(type='pointerdown', button=0, **at)], i + 5: [dict(type='pointerup', button=0, **at)]}


async def _aim(page, ev, height):
    """Give an event that names an element (`mk`, the watcher's number) or `away` (from which element) its place on the screen."""
    if 'away' in ev:
        ev['x'], ev['y'] = await page.evaluate('id => window.__motionkWatch.away(...window.__motionkWatch.at(id))', ev['away'])
    else:
        x, y = await page.evaluate('([id, fx, fy]) => window.__motionkWatch.at(id, fx, fy)', [ev['mk'], *ev.get('at', (.5, .5))])
        if ev['type'] != 'wheel':
            ev['x'], ev['y'] = x, y
        else:                                            # scroll until it stands in the middle of the screen
            ev['deltaY'] = round((y - height / 2) * ev.get('part', 1))


def _filter_changed_elements(elements, prev_by_id):
    """Keep elements that are new or changed since the previous frame (always full on frame 0)."""
    if prev_by_id is None:
        return elements, {e['id']: e for e in elements}
    changed = []
    curr_by_id = {}
    for e in elements:
        eid = e['id']
        curr_by_id[eid] = e
        if prev_by_id.get(eid) != e:
            changed.append(e)
    return changed, curr_by_id


async def _record_page_async(
    url,
    out_dir,
    *,
    fps=60,
    frame_count=60,
    viewport=(1440, 900),
    device_pixel_ratio=1,
    inputs=None,
    collect_hints=True,
    hints_diff_only=False,
    random_seed=1,
    fixed_date='2026-01-01T00:00:00Z',
    wait_fonts=True,
    network_idle_ms=200,
    record_har=True,
    har_replay_path=None,
    override=None,
    notes='',
    watch=False,
    pictures=True,
    change=None,
    gpu=None,
    enter=None,
):
    out_dir = os.path.abspath(out_dir)
    frames_dir = os.path.join(out_dir, 'frames')
    os.makedirs(frames_dir, exist_ok=True)

    css_w, css_h = int(viewport[0]), int(viewport[1])
    dpr = float(device_pixel_ratio)
    events = _load_inputs(inputs)
    events_by_frame = {}
    for ev in events:
        events_by_frame.setdefault(int(ev['frame']), []).append(ev)

    # Copy init script into bundle so replay.json is self-contained
    init_script_name = 'freeze-clock-and-seed.js'
    init_script_dest = os.path.join(out_dir, init_script_name)
    shutil.copyfile(CLOCK_JS_PATH, init_script_dest)
    clock_js = Path(CLOCK_JS_PATH).read_text(encoding='utf-8')
    fixed_date_ms = _parse_iso_ms(fixed_date)
    init_bootstrap = (
        f'window.__MOTIONK_INIT__ = {json.dumps({"fixedDateMs": fixed_date_ms, "seed": int(random_seed)})};\n'
        + clock_js
    )

    is_http = url.startswith('http://') or url.startswith('https://')
    har_name = 'capture.har' if (is_http and (record_har or har_replay_path)) else None
    har_dest = os.path.join(out_dir, har_name) if har_name else None

    # Normalize override: None | str | {"kind": "script"|"html", "path": "..."}
    ov_spec = None
    if override is not None:
        if isinstance(override, str):
            kind = 'html' if override.lower().endswith(('.html', '.htm')) else 'script'
            ov_spec = {'kind': kind, 'path': os.path.abspath(override)}
        else:
            ov_spec = {'kind': override['kind'], 'path': os.path.abspath(override['path'])}

    dt_ms = 1000.0 / float(fps)
    ahead = ''
    if watch and not ov_spec:                        # what goes in front of every worker's script (worker.js)
        read = lambda name: Path(HERE, name).read_text(encoding='utf-8')
        follow, ahead = read('worker.js').split('/*AHEAD*/')
        for name, text in (('INIT', json.dumps({'fixedDateMs': fixed_date_ms, 'seed': int(random_seed)})), ('CLOCK', clock_js), ('GLWATCH', read('glwatch.js'))):
            ahead = ahead.replace(f'/*{name}*/', text)

    async with async_playwright() as p:
        browser = await _launch(p, _CHROMIUM_ARGS + (_GPU_ARGS if use_gpu(gpu) else []) + ([f'--force-device-scale-factor={dpr:g}'] if dpr != 1 else []))
        ctx_kwargs = {
            'viewport': {'width': css_w, 'height': css_h},
            'device_scale_factor': dpr,
        }
        if is_http and record_har and not har_replay_path:
            ctx_kwargs['record_har_path'] = har_dest
            ctx_kwargs['record_har_mode'] = 'full'

        ctx = await browser.new_context(**ctx_kwargs)
        await ctx.add_init_script(init_bootstrap)
        if change:                                   # a script that alters the page before its own scripts run (causes.py)
            await ctx.add_init_script(change)

        page = await ctx.new_page()
        workers = []
        page.on('worker', lambda w: workers.append(asyncio.ensure_future(_keep_asking(w))))
        if har_replay_path and os.path.isfile(har_replay_path):
            await page.route_from_har(_unlooped(har_replay_path, out_dir), update=False)
            if har_dest and os.path.abspath(har_replay_path) != os.path.abspath(har_dest):
                shutil.copyfile(har_replay_path, har_dest)

        cdp = await ctx.new_cdp_session(page)
        if watch:
            if not ov_spec:                          # our own copy has nothing to write down
                await ctx.add_init_script(f'window.__motionkAhead = {json.dumps(ahead)};\n{follow}')
                await ctx.add_init_script(path=os.path.join(HERE, 'glwatch.js'))

                async def started(r):                # a worker's own script, asked for under a marked address
                    got = await r.fetch(url=re.sub(r'[?&]__motionk_worker(?=#|$)', '', r.request.url))
                    await r.fulfill(response=got, body=ahead + '\n' + await got.text() if got.ok else None)
                await page.route(re.compile(r'[?&]__motionk_worker(#|$)'), started)
            await ctx.add_init_script(path=os.path.join(HERE, 'watch.js'))

        if ov_spec and ov_spec['kind'] == 'html':
            html_text = Path(ov_spec['path']).read_text(encoding='utf-8')
            await page.set_content(html_text, wait_until='load')
        else:
            if ov_spec and ov_spec['kind'] == 'document':
                # our own page at the site's address, so its fonts and images still count as same-origin
                doc, served = Path(ov_spec['path']).read_text(encoding='utf-8'), []
                # the browser spells addresses its own way: https://Example.com is asked for as https://example.com/
                asked = (await page.evaluate('u => new URL(u).href', url)).split('#')[0]

                async def serve(r):
                    served.append(1)
                    await r.fulfill(body=doc, content_type='text/html; charset=utf-8')
                await page.route(lambda u: u.split('#')[0] == asked, serve)
            ours = bool(ov_spec and ov_spec['kind'] == 'document')
            try:
                await page.goto(url, wait_until='domcontentloaded' if ours else 'load', timeout=90000 if ours else 20000)       # ours has all its data inside
                if ours:                             # pictures, but not a video that was never recorded to its end
                    await page.evaluate('''() => Promise.race([window.__motionk.wait(6000), Promise.all((all =>
                        all('img').map(i => i.complete || new Promise(r => { i.onload = i.onerror = r; })).concat(
                        all('link[rel=stylesheet]').map(l => l.sheet || new Promise(r => { l.onload = l.onerror = r; }))))(
                        function all(q, r = document) { return [...r.querySelectorAll(q)].concat(...[...r.querySelectorAll('*')].map(e => window.__motionk.shadow(e)).filter(Boolean).map(s => all(q, s))); }))]).then(() => window.__motionkReady)''')
            except PlaywrightTimeout:                # one stuck request (often a video) must not sink the run
                await page.wait_for_selector('body', timeout=5000, state='attached')
            if ours and not served:                  # or the original would be compared with itself
                raise RuntimeError(f'the browser never asked for our copy of {url}')

        stuck = []

        async def soon(work, what):
            try:
                return await asyncio.wait_for(work, STUCK_S)
            except asyncio.TimeoutError:
                stuck.append(what)
                raise RuntimeError(f'the browser stopped answering at {what}') from None

        if wait_fonts:
            await soon(page.evaluate('() => document.fonts ? document.fonts.ready : Promise.resolve()'), 'the fonts')
        if is_http and network_idle_ms and network_idle_ms > 0:
            try:
                await page.wait_for_load_state('networkidle', timeout=max(1000, int(network_idle_ms) * 5))
            except Exception:
                pass

        if ov_spec and ov_spec['kind'] == 'script':
            await page.evaluate(_DISABLE_ANIMATIONS_JS)
            await page.add_script_tag(path=ov_spec['path'])

        browser_version = browser.version
        user_agent = await page.evaluate('() => navigator.userAgent')

        hints_fh = open(os.path.join(out_dir, 'hints.jsonl'), 'w', encoding='utf-8') if collect_hints else None
        prev_elements = None
        pending_inputs = []
        watched = []

        # Align frameTimeTicks to an exact integer-ms offset relative to the current timeline
        # so CSS/WAAPI animations never straddle Chromium's 0.1 ms timer quantization across runs.
        base_ticks = _BEGIN_FRAME_BASE_TICKS_MS

        # Warm-up: some Chromium builds (e.g. 161 on Windows) return hasDamage without screenshotData
        # for the very first BeginFrame after navigation. Step before t=0 until it produces a picture.
        prev_png_bytes = None
        for w in range(10):
            wr = await soon(cdp.send('HeadlessExperimental.beginFrame', {
                'frameTimeTicks': base_ticks - (10 - w) * dt_ms,
                'interval': dt_ms,
                'screenshot': {'format': 'png'},
            }), 'the first picture')
            if wr.get('screenshotData'):
                prev_png_bytes = base64.b64decode(wr['screenshotData'])
                break

        try:
            gate, way_in, given, i = _Gate(enter if watch and not ov_spec else None, int(frame_count), viewport), {}, [], -1
            while (i := i + 1) < int(frame_count) + gate.origin:
                t_ms, at = i * dt_ms, f'frame {i} of {int(frame_count) + gate.origin}'
                await soon(page.evaluate('(t) => window.__motionk && window.__motionk.setTime(t)', t_ms), at)

                # Deterministically step CSS/WAAPI animations on the exact frame clock so
                # Chromium's per-process TimeClamper (0.1 ms jitter) cannot cause pixel diffs.
                await soon(page.evaluate('(t) => window.__motionk && window.__motionk.step(t)', t_ms), at)

                await soon(page.evaluate('(t) => { if (window.__motionkSeek) window.__motionkSeek(t); if (window.__motionkWatch) window.__motionkWatch.arm(); }', t_ms), at)
                res = await soon(cdp.send('HeadlessExperimental.beginFrame', {
                    'frameTimeTicks': base_ticks + t_ms,
                    'interval': dt_ms,
                    **({'screenshot': {'format': 'png'}} if pictures else {}),       # only the numbers are wanted: the page still draws, nothing is saved
                }), at)
                b64 = res.get('screenshotData')
                if not pictures:
                    png_bytes = None
                elif b64:
                    png_bytes = base64.b64decode(b64)
                    prev_png_bytes = png_bytes
                elif not res.get('hasDamage', True) and prev_png_bytes is not None:
                    # Nothing changed on screen this frame; reuse the previous lossless PNG.
                    png_bytes = prev_png_bytes
                else:
                    raise RuntimeError(f'HeadlessExperimental.beginFrame returned no screenshotData at frame {i}')

                if png_bytes:
                    Path(frames_dir, f'{i:06d}.png').write_bytes(png_bytes)

                if watch:
                    watched.append(await soon(page.evaluate('() => window.__motionkWatch.read()'), at))
                if hints_fh is not None:
                    h = await soon(page.evaluate(_HINTS_JS), at)
                    els = h['elements']
                    if hints_diff_only:
                        els, prev_elements = _filter_changed_elements(els, prev_elements)
                    row = {
                        'frame': i,
                        'timeline_ms': h['timeline_ms'],
                        'clock_ms': t_ms,
                        'scroll': h['scroll'],
                        'elements': els,
                    }
                    hints_fh.write(json.dumps(row, separators=(',', ':')) + '\n')

                way_in = await gate.frame(page, i) or way_in
                for ev in way_in.get(i, []) + (events_by_frame.get(i - gate.origin, []) if not gate.entered or i >= gate.origin else []):
                    given.append(dict(ev, frame=i))
                    if 'mk' in ev or 'away' in ev:       # aimed at an element: where is it in this very frame?
                        await _aim(page, ev, viewport[1])
                    pending_inputs.append(_schedule_input(cdp, ev))
                if pending_inputs:
                    # Yield briefly so CDP sends the queued input before the next beginFrame
                    await asyncio.sleep(0.002)
                    # Prune completed input tasks
                    pending_inputs = [t for t in pending_inputs if not t.done()]
            if watch:
                still = await page.evaluate('() => window.__motionkWatch.still()')
                if still.get('gl') is not None:
                    Path(os.path.join(out_dir, 'gl.json')).write_text(json.dumps(still.pop('gl'), separators=(',', ':')), encoding='utf-8')
                Path(os.path.join(out_dir, 'still.html')).write_text('<!doctype html>\n' + still.pop('html'), encoding='utf-8')
                Path(os.path.join(out_dir, 'watch.json')).write_text(json.dumps(dict(frames=watched, entered=gate.entered, waits=gate.waits, **still), separators=(',', ':')), encoding='utf-8')
        finally:
            pending_inputs += workers
            for t in pending_inputs:
                if not t.done():
                    t.cancel()
            if pending_inputs:
                await asyncio.gather(*pending_inputs, return_exceptions=True)
            if hints_fh is not None:
                hints_fh.close()
            if stuck:                                # it may not answer this either
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(browser.close(), 10)
            else:
                await ctx.close()
                await browser.close()

    if gate.entered:                                 # what was really done, and when
        events, frame_count = given, int(frame_count) + gate.origin

    # Write inputs.jsonl
    with open(os.path.join(out_dir, 'inputs.jsonl'), 'w', encoding='utf-8') as fh:
        for ev in events:
            fh.write(json.dumps(ev, separators=(',', ':')) + '\n')

    # Write manifest.json
    manifest = {
        'bundle_version': 1,
        'source': {
            'kind': 'browser',
            'url': url,
            'browser': f'Chromium {browser_version}',
            'user_agent': user_agent,
        },
        'viewport': {
            'css_width': css_w,
            'css_height': css_h,
            'device_pixel_ratio': dpr,
        },
        'frame_size_px': [int(round(css_w * dpr)), int(round(css_h * dpr))],
        'clock': {
            'mode': 'virtual',
            'fps': fps,
            'frame_count': int(frame_count),
            'frame_times_ms': 'uniform',
        },
        'frames': {
            'format': 'png',
            'color_space': 'srgb',
            'lossless': True,
            'saved': bool(pictures),
        },
        'recorder': {
            'name': 'motiontrack.web.recorder',
            'version': '0.1.0',
            'commit': _git_commit_short(),
        },
        'notes': notes,
    }
    with open(os.path.join(out_dir, 'manifest.json'), 'w', encoding='utf-8') as fh:
        json.dump(manifest, fh, indent=2)

    # Write replay.json
    replay = {
        'url': url,
        'viewport': {
            'css_width': css_w,
            'css_height': css_h,
            'device_pixel_ratio': dpr,
        },
        'fps': fps,
        'frame_count': int(frame_count),
        'warmup': {
            'wait_fonts': bool(wait_fonts),
            'network_idle_ms': int(network_idle_ms),
        },
        'init_script': init_script_name,
        'random_seed': int(random_seed),
        'fixed_date': fixed_date,
        'gpu': use_gpu(gpu),
        'network': har_name,
        'inputs': 'inputs.jsonl',
        'override': ov_spec,
    }
    with open(os.path.join(out_dir, 'replay.json'), 'w', encoding='utf-8') as fh:
        json.dump(replay, fh, indent=2)

    return out_dir


def record_page(url, out_dir, **kwargs):
    """Drive a page on a frozen, stepped CDP clock and write a Capture Bundle v1 directory."""
    return asyncio.run(_record_page_async(url, out_dir, **kwargs))


def _landed(har_path, url):
    """Where the saved page really lives. Redirects between www and non-www, replayed from a file, can send the browser in a circle."""
    seen, at = set(), url.split('#')[0]
    for e in json.loads(Path(har_path).read_text(encoding='utf-8'))['log']['entries']:
        r, u = e['response'], e['request']['url']
        if u != at and u not in seen:
            continue
        if 300 <= r['status'] < 400 and r.get('redirectURL'):
            seen.add(u)
            at = urljoin(u, r['redirectURL'])
        elif u == at:
            return u if seen else url
    return url


def _unlooped(har_path, out_dir):
    """The recording without redirects from an address that also answered with a page (sign-in bounces, www back and forth):
    the replay would answer with the redirect every time and never arrive."""
    har = json.loads(Path(har_path).read_text(encoding='utf-8'))
    E = har['log']['entries']
    key = lambda e: (e['request']['method'], e['request']['url'])
    real = {key(e) for e in E if 200 <= e['response']['status'] < 300}
    keep = [e for e in E if not (300 <= e['response']['status'] < 400 and e['response']['status'] != 304 and key(e) in real)]
    if len(keep) == len(E):
        return har_path
    har['log']['entries'] = keep
    out = os.path.join(out_dir, 'replayed.har')
    Path(out).write_text(json.dumps(har), encoding='utf-8')
    return out


def replay_bundle(bundle_dir, out_dir, override=None, collect_hints=True, frame_limit=None, frame_total=None, **kwargs):
    """Replay an existing Capture Bundle v1 directory into out_dir, optionally with an override."""
    bundle_dir = os.path.abspath(bundle_dir)
    replay = json.loads(Path(os.path.join(bundle_dir, 'replay.json')).read_text(encoding='utf-8'))
    vp = replay['viewport']
    warmup = replay.get('warmup', {})
    inputs_path = os.path.join(bundle_dir, replay['inputs']) if replay.get('inputs') else None
    har_path = os.path.join(bundle_dir, replay['network']) if replay.get('network') else None
    ov = override if override is not None else replay.get('override')

    return record_page(
        _landed(har_path, replay['url']) if har_path and os.path.isfile(har_path) else replay['url'],
        out_dir,
        fps=replay['fps'],
        frame_count=frame_total or min(replay['frame_count'], frame_limit or replay['frame_count']),
        viewport=(vp['css_width'], vp['css_height']),
        device_pixel_ratio=vp.get('device_pixel_ratio', 1),
        inputs=kwargs.pop('inputs', inputs_path),
        collect_hints=collect_hints,
        random_seed=replay.get('random_seed', 1),
        fixed_date=replay.get('fixed_date', '2026-01-01T00:00:00Z'),
        wait_fonts=warmup.get('wait_fonts', True),
        network_idle_ms=warmup.get('network_idle_ms', 0),
        record_har=False,
        har_replay_path=har_path,
        override=ov,
        gpu=kwargs.pop('gpu', replay.get('gpu', False)),              # a comparison means nothing between two ways of drawing
        **kwargs,
    )


def main(argv=None):
    ap = argparse.ArgumentParser(description='MotionK frozen-clock website recorder (Capture Bundle v1)')
    sub = ap.add_subparsers(dest='cmd', required=True)

    rec = sub.add_parser('record', help='Record a URL into a Capture Bundle v1 directory')
    rec.add_argument('url')
    rec.add_argument('out_dir')
    rec.add_argument('--fps', type=float, default=60)
    rec.add_argument('--frames', type=int, default=60)
    rec.add_argument('--width', type=int, default=1440)
    rec.add_argument('--height', type=int, default=900)
    rec.add_argument('--dpr', type=float, default=1.0)
    rec.add_argument('--inputs', default=None, help='Path to inputs.jsonl')
    rec.add_argument('--no-hints', action='store_true')
    rec.add_argument('--seed', type=int, default=1)

    rep = sub.add_parser('replay', help='Replay an existing Capture Bundle v1 directory')
    rep.add_argument('bundle_dir')
    rep.add_argument('out_dir')
    rep.add_argument('--override', default=None, help='Optional override JS or HTML file path')
    rep.add_argument('--no-hints', action='store_true')

    args = ap.parse_args(argv)
    if args.cmd == 'record':
        out = record_page(
            args.url,
            args.out_dir,
            fps=args.fps,
            frame_count=args.frames,
            viewport=(args.width, args.height),
            device_pixel_ratio=args.dpr,
            inputs=args.inputs,
            collect_hints=not args.no_hints,
            random_seed=args.seed,
        )
        print('recorded bundle:', out)
    elif args.cmd == 'replay':
        out = replay_bundle(
            args.bundle_dir,
            args.out_dir,
            override=args.override,
            collect_hints=not args.no_hints,
        )
        print('replayed bundle:', out)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
