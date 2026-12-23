"""One way in to everything that moves: a video file, a link, a film of ours, a web page, a picture.

    with Source('https://youtu.be/...') as s:
        s.w, s.h, s.fps, s.dur
        t, small = s.all(320)          every frame, small: times and N x h x w x 3
        s.at([1.2, 3.4])               full pictures at those times
        s.sound()                      n x 2 at 48 kHz, or None
"""
import base64
import io
import json
import os
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

HERE = Path(__file__).parent
RATE = 48000
GPU = (['--use-angle=d3d11'] if os.name == 'nt' else []) + ['--ignore-gpu-blocklist', '--enable-gpu', '--autoplay-policy=no-user-gesture-required']


def _decode(b):
    import cv2
    return cv2.imdecode(np.frombuffer(b, np.uint8), cv2.IMREAD_COLOR)[..., ::-1]


class Source:
    def __new__(cls, what, **k):
        if cls is not Source:
            return object.__new__(cls)
        s = str(what)
        if re.match(r'https?://', s):
            kind = VideoFile if re.search(r'\.(mp4|webm|mov|m4v|mkv|gif|m3u8)(\?|$)', s, re.I) else Link
        else:
            e = Path(s).suffix.lower()
            kind = {'.js': FilmFile, '.html': Page, '.htm': Page}.get(e, Pictures if e in ('.png', '.jpg', '.jpeg', '.webp') or Path(s).is_dir() else VideoFile)
        return object.__new__(kind)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def close(self):
        pass

    def sound(self):
        return None


class VideoFile(Source):
    def __init__(self, what, first=0., last=None):
        self.what = str(what)
        r = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'stream=codec_type,width,height,avg_frame_rate,duration:format=duration', '-of', 'json', self.what], capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError(f'cannot open {what}: {r.stderr.strip()[:300]}')
        d = json.loads(r.stdout)
        v = next((s for s in d['streams'] if s['codec_type'] == 'video'), None)
        if v is None:
            raise RuntimeError(f'{what} has no picture')
        self.w, self.h = v['width'], v['height']
        a, b = map(float, v['avg_frame_rate'].split('/'))
        self.fps = a / b if b else 30.
        self.dur = float(v.get('duration') or d['format'].get('duration') or 0)
        self.has_sound = any(s['codec_type'] == 'audio' for s in d['streams'])
        known = v.get('color_space') not in (None, 'unknown', 'reserved')
        self.exact = ('' if known or self.h < 720 or v.get('pix_fmt', '').startswith(('gbr', 'rgb')) else 'in_color_matrix=bt709:') + 'flags=area+accurate_rnd+full_chroma_int+full_chroma_inp'

    def all(self, width=320, first=0., last=None, most=60.):
        last = min(self.dur, self.dur if last is None else last)
        w, h = width // 2 * 2, round(width * self.h / self.w / 2) * 2
        fps = min(self.fps, most)
        p = subprocess.run(['ffmpeg', '-v', 'error', '-hwaccel', 'auto', '-ss', f'{first:.4f}', '-t', f'{last - first:.4f}', '-i', self.what, '-an', '-sn', '-vf', (f'fps={fps},' if fps < self.fps else '') + f'scale={w}:{h}:{self.exact}', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], capture_output=True)
        a = np.frombuffer(p.stdout, np.uint8)
        a = a[:len(a) // (w * h * 3) * (w * h * 3)].reshape(-1, h, w, 3)
        if not len(a):
            raise RuntimeError(p.stderr.decode(errors='replace')[:300] or 'no frames')
        return first + np.arange(len(a)) / fps, a

    def at(self, times, width=None):
        w = min(width or self.w, self.w)

        def one(t):
            t = min(max(t, 0), max(0, self.dur - 1.2 / self.fps))
            p = subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{t:.4f}', '-i', self.what, '-frames:v', '1', '-vf', f'scale={w}:-2:{self.exact},format=rgb24', '-f', 'image2pipe', '-c:v', 'bmp', '-'], capture_output=True)
            return _decode(p.stdout)
        with ThreadPoolExecutor(6) as ex:
            return list(ex.map(one, times))

    def sound(self):
        if not self.has_sound:
            return None
        p = subprocess.run(['ffmpeg', '-v', 'error', '-i', self.what, '-vn', '-f', 'f32le', '-ac', '2', '-ar', str(RATE), '-'], capture_output=True)
        return np.frombuffer(p.stdout, np.float32).reshape(-1, 2)


class Browser:
    """A hidden browser on its own thread, so it can be used from anywhere (also from inside a server that runs its own loop)."""

    def __init__(self, args=GPU):
        self.ex = ThreadPoolExecutor(1)
        self.args = args
        self.run(self._open)

    def _open(self):
        from playwright.sync_api import sync_playwright
        self.pw = sync_playwright().start()
        self.b = self.pw.chromium.launch(headless=True, args=self.args)

    def run(self, f, *a, **k):
        return self.ex.submit(f, *a, **k).result()

    def close(self):
        def f():
            self.b.close()
            self.pw.stop()
        try:
            self.run(f)
        finally:
            self.ex.shutdown(wait=False)


class Link(Source):
    """A video on a web page. It is watched, never saved: `hands` hidden windows each play their own piece at normal speed."""

    def __init__(self, what, first=0., last=None, hands=5):
        self.what, self.hands, self.got, self.w = str(what), hands, {}, None
        self.windows = [Browser() for _ in range(1)]
        try:
            i = self._go(self.windows[0])
        except Exception as e:
            self.close()
            if 'no playable video' in str(e) and not self.address[1]:       # an ordinary website: then the page itself is what moves
                self.__class__ = Page
                self.__init__(what)
                return
            raise
        self.w, self.h, self.dur, self.fps = i['w'], i['h'], i['dur'], 30.

    @property
    def address(self):
        m = re.search(r'(?:youtube\.com/(?:watch\?.*?v=|shorts/|embed/|live/)|youtu\.be/)([\w-]{11})', self.what)
        if m:
            return f'https://www.youtube-nocookie.com/embed/{m[1]}?autoplay=1&mute=1&controls=0', True
        m = re.search(r'vimeo\.com/(?:video/)?(\d+)', self.what)
        return (f'https://player.vimeo.com/video/{m[1]}?autoplay=1&muted=1&controls=0', True) if m else (self.what, False)

    def _go(self, win):
        url, frame = self.address

        def f():
            g = win.b.new_page(viewport={'width': 1920, 'height': 1080})
            win.page = g
            if frame:                                      # players want to sit inside a page
                g.route('http://localhost/watch', lambda r: r.fulfill(content_type='text/html', body=f'<body style="margin:0"><iframe width=1920 height=1080 allow="autoplay" style="border:0" src="{url}"></iframe>'))
                g.goto('http://localhost/watch', timeout=40000)
            else:
                g.goto(url, timeout=40000, wait_until='domcontentloaded')
            t, i = time.time(), None
            while time.time() - t < (25 if frame else 6):
                for fr in g.frames:
                    try:
                        fr.evaluate((HERE / 'watch.js').read_text(encoding='utf-8'))
                        i = fr.evaluate('MKWatch.info()')
                    except Exception:
                        i = None
                    if i and not frame and fr.evaluate("()=>[...document.querySelectorAll('video')].every(v=>v.loop||(v.autoplay&&v.muted&&!v.controls))"):
                        i = None                           # only moving wallpaper
                    if i and not i['ad'] and i['dur'] > .3:
                        win.frame = fr
                        fr.evaluate("()=>{document.querySelectorAll('video').forEach(v=>v.pause())}")
                        return i
                time.sleep(.15)
            said = g.evaluate('document.body.innerText.slice(0,200)')
            raise RuntimeError(f'no playable video found on {self.what} (page says: {said!r}). Try the link to the video itself, or a file.')
        return win.run(f)

    def all(self, width=320, first=0., last=None, most=60.):
        last = min(self.dur, self.dur if last is None else last)
        key = (width, first, last)
        if key in self.got:
            return self.got[key]
        n = max(1, min(self.hands, round((last - first) / 3)))
        more = [Browser() for _ in range(n - len(self.windows))]
        with ThreadPoolExecutor(n) as ex:
            list(ex.map(self._go, more))
            self.windows += more
            e = np.linspace(first, last, n + 1)
            parts = list(ex.map(lambda i: self.windows[i].run(lambda: self.windows[i].frame.evaluate('([a,b,w])=>MKWatch.run(a,b,w,true)', [max(0, float(e[i]) - .12), float(e[i + 1]) + .12, width])), range(n)))
        T, P = [], []
        self.pcm = np.zeros((int(last * RATE) + RATE, 2), np.float32)
        for i, p in enumerate(parts):
            raw, at, seen = base64.b64decode(p['pics']), 0, False
            for t, s in zip(p['t'], p['sizes']):
                if e[i] - 1e-4 <= t < e[i + 1] + (1 if i == n - 1 else 0) - 1e-4:
                    T.append(t)
                    P.append(raw[at:at + s])
                at += s
            if p['audio'] and p['at']:
                a = np.frombuffer(base64.b64decode(p['audio']), np.int16).reshape(-1, 2) / 32768.
                off = float(np.median([t - (k + 1) * p['block'] / RATE for k, t in p['at'][2:] or p['at']]))
                lo, hi = max(0., e[i]), e[i + 1]
                i0, i1 = int((lo - off) * RATE), int((hi - off) * RATE)
                a = a[max(0, i0):max(0, i1)]
                s = int(lo * RATE) + max(0, -i0)
                self.pcm[s:s + len(a)] = a[:len(self.pcm) - s]
        self.pcm = self.pcm[:int(last * RATE)]
        o = np.argsort(T)
        T = np.array(T)[o]
        with ThreadPoolExecutor(8) as ex:
            V = list(ex.map(lambda k: _decode(P[k]), o))
        if len(T) > 3:
            d = np.diff(T)
            f = 1 / np.median(d[d > 1e-3])
            self.fps = float(min((24, 25, 30, 50, 60, 24000 / 1001, 30000 / 1001, 60000 / 1001, f), key=lambda k: abs(k - f) + (.02 if k == f else 0)))
            # a heavy video drops frames while it plays: fetch those one by one
            gaps = [T[i] + k / self.fps for i in np.flatnonzero(d * self.fps > 2.5) for k in range(1, round(d[i] * self.fps))]
            self.missed = len(gaps)
            if 0 < len(gaps) <= 90:
                V += self.at([g + .4 / self.fps for g in gaps], width)
                T = np.concatenate([T, gaps])
                o = np.argsort(T)
                T, V = T[o], [V[k] for k in o]
        V = np.stack(V)
        self.got[key] = T, V
        return T, V

    def at(self, times, width=None):
        w = width or self.w
        n = len(self.windows)
        with ThreadPoolExecutor(n) as ex:
            parts = list(ex.map(lambda i: self.windows[i].run(lambda: self.windows[i].frame.evaluate('([t,w])=>MKWatch.at(t,w)', [[float(t) for t in times[i::n]], w])), range(n)))
        out = [None] * len(times)
        for i, p in enumerate(parts):
            for j, b in enumerate(p):
                out[i + j * n] = _decode(base64.b64decode(b))
        return out

    def sound(self):
        if not hasattr(self, 'pcm'):
            self.all()
        return self.pcm if np.abs(self.pcm).max(initial=0) > 1e-4 else None

    def close(self):
        for b in self.windows:
            try:
                b.close()
            except Exception:
                pass
        self.windows = []


class FilmFile(Source):
    """A film of ours (JavaScript that sets window.FILM), drawn on request: small pictures at half size, large ones in full."""

    def __init__(self, what, samples=10, **k):
        self.what, self.n = str(what), samples
        self.films = {}                                                    # share of the size -> (its thread, the film)
        f = self._film(.5)[1]
        self.w, self.h, self.fps, self.dur = f.w, f.h, f.fps, f.info['dur']

    def _film(self, scale):
        if scale not in self.films:
            from motiontrack.film.render import Film
            ex = ThreadPoolExecutor(1)
            try:
                self.films[scale] = ex, ex.submit(Film, self.what, 'd3d11', scale).result()
            except Exception:
                ex.shutdown(wait=False)
                raise
        return self.films[scale]

    def again(self):
        """The scene has changed on disk."""
        for ex, f in self.films.values():
            ex.submit(f.again).result()
        self.w, self.h, self.fps, self.dur = f.w, f.h, f.fps, f.info['dur']

    @property
    def errors(self):
        return [e for _, f in self.films.values() for e in f.errors]

    def _pics(self, times, w, n):
        from PIL import Image
        w = min(w, self.w)
        ex, f = self._film(.5 if w <= self.w * .5 else 1)
        h = round(self.h * w / self.w / 2) * 2
        p = ex.submit(f.pictures, [min(round(t * self.fps), f.frames - 1) for t in times], n).result()
        return [q if w == q.shape[1] else np.asarray(Image.fromarray(q).resize((w, h), Image.BOX if w * 2 < q.shape[1] else Image.LANCZOS)) for q in p]

    def at(self, times, width=None):
        return self._pics(times, width or self.w, 6 if width and width * 3 < self.w else self.n)

    def all(self, width=320, first=0., last=None, most=30.):
        last = min(self.dur, self.dur if last is None else last)
        t = np.arange(first, last - 1e-6, 1 / min(most, self.fps, 30))
        return t, np.stack(self._pics(t, width // 2 * 2, 4))

    def close(self):
        for ex, f in self.films.values():
            ex.submit(f.close).result()
            ex.shutdown(wait=False)
        self.films = {}


class Pictures(Source):
    """A picture, or a folder of numbered frames (24 a second)."""

    def __init__(self, what, fps=24., **k):
        p = Path(what)
        self.files = sorted(f for f in p.iterdir() if f.suffix.lower() in ('.png', '.jpg', '.jpeg', '.webp')) if p.is_dir() else [p]
        if not self.files:
            raise RuntimeError(f'no pictures in {what}')
        self.what, self.fps, self.dur = str(what), fps, len(self.files) / fps
        self.h, self.w = _decode(self.files[0].read_bytes()).shape[:2]

    def _one(self, i, w):
        import cv2
        a = _decode(self.files[min(max(int(i), 0), len(self.files) - 1)].read_bytes())
        return a if w >= a.shape[1] else cv2.resize(a, (w, round(a.shape[0] * w / a.shape[1] / 2) * 2), interpolation=cv2.INTER_AREA)

    def at(self, times, width=None):
        return [self._one(t * self.fps + 1e-6, width or self.w) for t in times]

    def all(self, width=320, first=0., last=None, most=60.):
        i = np.arange(round(first * self.fps), round(min(self.dur, last or self.dur) * self.fps))
        with ThreadPoolExecutor(8) as ex:
            return i / self.fps, np.stack(list(ex.map(lambda k: self._one(k, width // 2 * 2), i)))


INFO = "(()=>{const f=window.FILM||{},o={dur:f.dur||window.DURATION||0};for(const k of ['w','h','fps','bpm','sounds','music','scenes'])o[k]=f[k]||null;return JSON.parse(JSON.stringify(o))})()"


# every piece of text on the page: [words, left, top, right, bottom, opacity, how much of it something else covers]; leaning text is left out, its box says little
BOXES = '''(()=>{const G=new Map(),W=document.createTreeWalker(document.body,4),R=document.createRange();let n,k=0;
while((n=W.nextNode())&&k++<1500){const s=n.nodeValue.trim();if(!s)continue;let e=n.parentElement;if(!e||/SCRIPT|STYLE|TEMPLATE/.test(e.tagName))continue;R.selectNodeContents(n);const q=R.getBoundingClientRect();if(!q.width||!q.height)continue;const r={left:q.left,right:q.right,top:q.top+q.height*.2,bottom:q.bottom-q.height*.18,height:q.height*.62};
while(e.parentElement&&e.parentElement!==document.body&&/^inline/.test(getComputedStyle(e).display))e=e.parentElement;const g=G.get(e);
if(g){g[0]+=(r.left-g[3]>r.height*.12||r.top>g[4]-r.height*.4?' ':'')+s;g[1]=Math.min(g[1],r.left);g[2]=Math.min(g[2],r.top);g[3]=Math.max(g[3],r.right);g[4]=Math.max(g[4],r.bottom)}else G.set(e,[s,r.left,r.top,r.right,r.bottom])}
const O=[];for(const [e,g] of G){if(O.length>150)break;let o=1,a=0;for(let q=e;q;q=q.parentElement){const c=getComputedStyle(q);if(c.visibility==='hidden'&&q===e)o=0;o*=+c.opacity;if(c.transform!=='none'){const M=new DOMMatrix(c.transform);a+=Math.atan2(M.b,M.a)*57.3;if(Math.abs(M.m34)+Math.abs(M.m13)+Math.abs(M.m23)>.0001)a+=400}}if(o<.05||Math.abs((a+540)%360-180)>3||Math.abs(a)>360)continue;
let c=0,m=0;for(let i=1;i<10;i+=2){const x=g[1]+(g[3]-g[1])*i/10,y=(g[2]+g[4])/2;if(x<0||y<0||x>=innerWidth||y>=innerHeight)continue;m++;for(let t=document.elementFromPoint(x,y);t&&t!==e&&!e.contains(t)&&!t.contains(e);t=t.parentElement){const s=getComputedStyle(t);if(/^(IMG|CANVAS|VIDEO|svg|path|circle|rect)$/.test(t.tagName)||s.backgroundImage!=='none'||!/^(transparent|rgba\\(.*, 0(\\.[0-4]\\d*)?\\))$/.test(s.backgroundColor)){c++;break}}}
O.push([g[0].slice(0,40),...g.slice(1,5).map(v=>Math.round(v*10)/10),Math.round(o*100)/100,m?c/m:0])}return O})()'''


class Page(Source):
    """A web page or an HTML file on a frozen clock: whatever draws it (CSS, GSAP, three.js, canvas), every frame comes out exact.

    `dur` seconds are shown (a page can say it itself with window.DURATION); `scroll` pixels a second for a page that moves when scrolled.
    """

    def __init__(self, what, dur=None, fps=None, size=None, scroll=0, hands=None, **k):
        from motiontrack.web.recorder import _CHROMIUM_ARGS
        self.what, self.fps, (self.w, self.h), self.scroll, self.hands, self.errors = str(what), fps or 60., size or (1920, 1080), scroll, hands or max(1, min(8, (os.cpu_count() or 4) // 2)), []
        self.args = _CHROMIUM_ARGS + GPU + ['--enable-gpu-rasterization']
        self.url = self.what if re.match(r'\w+://', self.what) else Path(self.what).resolve().as_uri()
        self.given = dur, fps
        w = self.window = self._window()
        self.info = w.run(lambda: w.page.evaluate(INFO))
        self.dur = dur or self.info['dur'] or 8.
        self.fps = float(fps or self.info['fps'] or 60)
        want = size or (self.info['w'] or self.w, self.info['h'] or self.h)
        if tuple(want) != (self.w, self.h):                 # the page knows its own size: open it again that way
            self.w, self.h = want
            w.close()
            self.errors.clear()
            self.window = self._window()
        self.info.update(w=self.w, h=self.h, fps=self.fps, dur=self.dur)

    def _window(self):
        b = Browser(self.args)

        def f():
            c = b.b.new_context(viewport={'width': self.w, 'height': self.h})
            c.add_init_script((HERE.parent / 'web' / 'clock.js').read_text(encoding='utf-8'))
            b.page = c.new_page()
            from motiontrack.film.render import faults
            faults(b.page, self.errors)
            b.cdp = c.new_cdp_session(b.page)
            b.base, b.ms = 1e7, 0.
            self._load(b)
        b.run(f)
        return b

    def _load(self, b):
        """The page from the start (again), in a window that is open already."""
        b.base += b.ms + 1000
        try:
            b.page.goto(self.url, wait_until='load', timeout=25000)
        except Exception:
            b.page.wait_for_selector('body', timeout=5000, state='attached')
        b.page.evaluate('Promise.race([window.__motionk.wait(8000),Promise.all([document.fonts.ready,window.READY])])')
        b.ms = -1.
        for k in range(10):                             # the first pictures after loading may be empty
            if b.cdp.send('HeadlessExperimental.beginFrame', {'frameTimeTicks': b.base - (10 - k) * 16, 'interval': 16, 'screenshot': {'format': 'jpeg'}}).get('screenshotData'):
                break

    def again(self):
        """The page has changed on disk."""
        self.errors.clear()
        b = self.window
        b.run(lambda: self._load(b))
        i = b.run(lambda: b.page.evaluate(INFO))
        if (i['w'] or self.w, i['h'] or self.h) != (self.w, self.h):
            raise RuntimeError('another size')
        self.dur, self.fps = self.given[0] or i['dur'] or 8., float(self.given[1] or i['fps'] or 60)
        self.info = {**i, 'w': self.w, 'h': self.h, 'fps': self.fps, 'dur': self.dur}

    def _frames(self, want, take, fmt='jpeg', seen=None):
        """Move the page forward through the times `want` (ms); `take(ms, picture)` for each. Every frame in between is stepped too, so pages that count frames stay right."""
        b, want = self.window, sorted(set(want))
        if want and want[0] <= b.ms:                        # time only goes forwards: start over
            b.run(lambda: self._load(b))

        def f():
            step, last, k = 1000 / self.fps, None, int(b.ms // (1000 / self.fps)) + 1
            for ms in want:
                between = []
                while k * step < ms - .4 * step:
                    if k * step > b.ms:
                        between.append(k * step)
                    k += 1
                for x in range(0, len(between), 12):        # frames nobody looks at: the page lives through them, the browser draws only now and then
                    self._tick(b, between[x:x + 12])
                r = self._tick(b, ms, fmt)
                if not r:                                   # nothing moved, so the browser sends nothing
                    r = last or b.cdp.send('Page.captureScreenshot', {'format': fmt})['data']
                last = r
                take(ms, base64.b64decode(r))
                if seen and round(ms / step) % max(1, round(self.fps / 10)) == 0:
                    seen(ms, b.page.evaluate(BOXES))
                while k * step <= b.ms + 1e-6:
                    k += 1
        b.run(f)

    def _tick(self, b, ms, fmt=None):
        T = ms if isinstance(ms, list) else [ms]
        ms = T[-1]
        b.page.evaluate('async T=>{for(const t of T){await __motionk.setTime(t);__motionk.step(t);if(window.__motionkSeek)__motionkSeek(t);' + (f'scrollTo(0,t/1000*{self.scroll})' if self.scroll else '') + '}}', T)
        a = {'frameTimeTicks': b.base + ms, 'interval': 1000 / self.fps}
        if fmt:
            a['screenshot'] = {'format': fmt, 'optimizeForSpeed': True, **({'quality': 96} if fmt == 'jpeg' else {})}
        b.ms = ms
        return b.cdp.send('HeadlessExperimental.beginFrame', a).get('screenshotData')

    def frames(self, idx, width=None, fmt='jpeg'):
        import cv2
        from .hand import Hands
        out, w = {}, width or self.w
        dec = ThreadPoolExecutor(8)

        def picture(raw):
            a = _decode(raw)
            return a if w >= a.shape[1] else cv2.resize(a, (w, round(a.shape[0] * w / a.shape[1] / 2) * 2), interpolation=cv2.INTER_AREA)
        ms = {round(i * 1000 / self.fps, 6): i for i in sorted(set(idx))}

        def take(t, raw):
            out[ms[t]] = dec.submit(picture, raw)
        n = min(self.hands, len(ms) // 40)
        if n < 2:
            self._frames(list(ms), take, fmt)
        else:
            H = Hands(self, n)
            try:
                H.draw([list(q) for q in np.array_split(list(ms), n)], take, fmt)
            finally:
                H.close()
        return [out[i].result() for i in idx]

    def video(self, out, sound=None, blur=.5, most=12, first=0, last=None, quality=16):
        """The page as a video. `blur` = part of a frame the shutter is open (0 = none); the faster something moves, the more moments are averaged."""
        from .hand import Hands
        t0 = time.time()
        out, last = Path(out), round(self.dur * self.fps) if last is None else last
        blocks = np.array_split(np.arange(first, last), max(1, -(-(last - first) // 900)))     # a long film in pieces, so memory stays small
        parts, K, self.boxes = [], [], {}
        H = Hands(self, max(1, min(self.hands, (last - first) // 25)))
        try:
            for i, F in enumerate(blocks):
                p, k = self._piece(H, [int(f) for f in F], out.with_name(f'{out.stem}.part{i}'), blur, most, quality)
                parts += p
                K.append(k)
        except BaseException:
            for p in out.parent.glob(f'{out.stem}.part*'):
                p.unlink(missing_ok=True)
            raise
        finally:
            H.close()
        self.samples = np.concatenate(K)
        lst = out.with_suffix('.txt')
        lst.write_text(''.join(f"file '{p.resolve().as_posix()}'\nduration {d:.6f}\n" for p, d in parts), encoding='utf-8')
        subprocess.run(['ffmpeg', '-y', '-v', 'error', '-f', 'concat', '-safe', '0', '-i', str(lst)] + (['-i', str(sound)] if sound else []) + ['-c:v', 'copy'] + (['-c:a', 'aac', '-b:a', '320k', '-shortest'] if sound else []) + ['-movflags', '+faststart', str(out)], check=True)
        for p in [lst, *(p for p, _ in parts)]:
            p.unlink()
        return time.time() - t0

    def _piece(self, H, F, stem, blur, most, quality):
        import cv2
        step, n = 1000 / self.fps, min(len(H.p), max(1, len(F) // 12))
        pool, lock = ThreadPoolExecutor(12), threading.Condition()
        raw, grey, own = {f: [] for f in F}, {}, threading.local()

        def small(b):
            a = cv2.imdecode(np.frombuffer(b, np.uint8), cv2.IMREAD_COLOR)
            return cv2.cvtColor(cv2.resize(a, (self.w // 4, self.h // 4), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)

        def take(ms, b):
            if broken:
                raise broken[0]
            f = int((ms + 1e-4) // step)
            if blur and f not in grey:
                grey[f] = pool.submit(small, b)
            with lock:
                raw[f].append(b)
                lock.notify_all()

        def whole(f):
            B = raw.pop(f)
            m = own.m = getattr(own, 'm', None)                             # each thread keeps its big array: asking for a new one costs more than the sum
            if m is None:
                m = own.m = np.empty((self.h, self.w, 3), np.uint16)
            for j, b in enumerate(B):
                a = cv2.imdecode(np.frombuffer(b, np.uint8), cv2.IMREAD_COLOR)
                if a.shape[:2] != (self.h, self.w):
                    a = cv2.resize(a, (self.w, self.h))
                if len(B) > 1:
                    m.__setitem__(..., a) if j == 0 else cv2.add(m, a, dst=m, dtype=cv2.CV_16U)
            return a if len(B) == 1 else cv2.convertScaleAbs(m, alpha=1 / len(B))
        enc = ['-c:v', 'h264_nvenc', '-preset', 'p5', '-tune', 'hq', '-rc', 'vbr', '-cq', str(quality), '-b:v', '0', '-spatial-aq', '1']
        soft = ['-c:v', 'libx264', '-preset', 'fast', '-crf', str(quality)]
        broken = []

        def write(i, E):
            start = lambda e: subprocess.Popen(['ffmpeg', '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-s', f'{self.w}x{self.h}', '-r', str(self.fps), '-i', '-', '-vf', 'scale=out_color_matrix=bt709:out_range=tv,format=yuv420p', *e, '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709', '-color_range', 'tv', str(files[i])], stdin=subprocess.PIPE, stderr=subprocess.PIPE)
            p, wait, sent = start(enc), [], []

            def put(a):
                nonlocal p
                if len(sent) < 4:
                    sent.append(a)
                try:
                    p.stdin.write(a.data)
                except OSError:
                    if len(sent) >= 4:
                        raise RuntimeError('the video could not be written: ' + p.stderr.read().decode(errors='replace')[-300:]) from None
                    p = start(soft)                                          # no graphics card that encodes, or too many videos at once
                    for q in sent:
                        p.stdin.write(q.data)
            try:
                for f in E:                                                  # written as soon as all its moments are there
                    with lock:
                        lock.wait_for(lambda: broken or len(raw[f]) >= need[f])
                    if broken:
                        return
                    wait.append(pool.submit(whole, f))
                    if len(wait) > 6:
                        put(wait.pop(0).result())
                for w in wait:
                    put(w.result())
                p.stdin.flush()
            except BaseException as e:
                with lock:
                    broken.append(e)
                    lock.notify_all()
                raise
            finally:
                try:
                    p.stdin.close()
                except OSError:
                    pass
                said = p.stderr.read().decode(errors='replace')
                if p.wait() and not broken:
                    if len(sent) < 4:                                        # a very short piece: the encoder said no only at the end
                        p = start(soft)
                        p.communicate(b''.join(q.tobytes() for q in sent))
                    if p.returncode:
                        raise RuntimeError('the video could not be written: ' + said[-300:])

        def split(cost):
            """The frames in stretches that take about equally long."""
            c = np.cumsum(cost) / sum(cost) * n
            return [q for q in ([f for f, x in zip(F, c - np.asarray(cost) / sum(cost) * n) if int(min(x + 1e-9, n - 1)) == i] for i in range(n)) if q]
        writers, jobs, files, K = ThreadPoolExecutor(8), [], [], np.ones(len(F), int)

        def begin(E):
            files.extend(stem.with_name(f'{stem.name}_{i}.mp4') for i in range(len(E)))
            jobs.extend(writers.submit(write, i, e) for i, e in enumerate(E))
        try:
            # first every frame once, sharp; that shows how fast things go. Then the extra moments for the fast ones
            need, E = dict.fromkeys(F, 1), split([1] * len(F))
            if not blur:
                begin(E)
            H.draw([[f * step for f in e] for e in E], take, seen=lambda ms, x: self.boxes.__setitem__(ms / 1000, x))
            if blur:
                def speed(f):
                    a, b = grey[f].result(), grey[f + 1].result()
                    if np.array_equal(a, b):
                        return 0.
                    v = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_ULTRAFAST).calc(a, b, None)
                    edge = cv2.distanceTransform((cv2.absdiff(a, b) > 48).astype(np.uint8), cv2.DIST_L2, 3).max() * 2     # a plain shape shows no flow inside: there the strip it uncovers is as wide as the step
                    return 4 * float(max(np.percentile(np.hypot(v[..., 0], v[..., 1]), 99.5), edge))
                v = np.array(list(pool.map(speed, F[:-1])) + [0.]) if len(F) > 1 else np.zeros(1)
                v = np.maximum(v, np.concatenate([[0], v[:-1]]))
                K = np.clip(np.ceil(v * blur / 4), 1, most).astype(int)
                need = {f: int(k) for f, k in zip(F, K)}
                E = split(K - .9)
                begin(E)
                H.draw([[(f + j * blur / need[f]) * step for f in e for j in range(1, need[f])] for e in E], take, 'jpeg')     # only ever seen averaged
        except BaseException as e:
            with lock:
                broken.append(e)
                lock.notify_all()
            raise
        finally:
            writers.shutdown()
            pool.shutdown()
        for j in jobs:
            j.result()
        return [(p, len(e) / self.fps) for p, e in zip(files, E)], K

    def at(self, times, width=None):
        return self.frames([round(t * self.fps) for t in times], width)

    def all(self, width=320, first=0., last=None, most=30.):
        k = max(1, round(self.fps / most))
        i = np.arange(round(first * self.fps), round(min(self.dur, last or self.dur) * self.fps), k)
        return i / self.fps, np.stack(self.frames(list(i), width // 2 * 2))

    def close(self):
        self.window.close()
