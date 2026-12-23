"""Draw a film (a JavaScript file that sets window.FILM) to a video, exactly and fast.

    python -m motiontrack.film.render ad.js ad.mp4            the whole film
    python -m motiontrack.film.render ad.js sheet.png --sheet 0 6 .2     a look at part of it
"""
import argparse
import http.server
import json
import math
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).parent
PAGE = """<!doctype html><meta charset=utf-8><body style="margin:0;background:#222"><canvas id=c></canvas>
<script src=/film.js></script><script src=/glass.js></script><script src=/open.js></script><script src=/scene/%s></script><script>
window.ready=(async()=>{await Promise.all(['100','200','300','400','500','600','700'].map(w=>document.fonts.load(w+' 40px Geist')).concat((window.FILM&&FILM.fonts||[]).map(f=>document.fonts.load(f))));
if(!window.FILM) throw Error('the file has to set window.FILM = {w, h, fps, dur, draw(t, S) {...}}');
const S=window.S=new MKFilm.Stage(document.getElementById('c'),FILM,+(new URLSearchParams(location.search).get('k')||1)); if(FILM.load) await FILM.load(S); S.track={}; S.frame(0,{n:1}); S.track={};
return {w:S.w,h:S.h,W:S.W,H:S.H,fps:FILM.fps||60,dur:FILM.dur,sounds:FILM.sounds||[],bpm:FILM.bpm,hero:FILM.hero||[],allow:FILM.allow||[],scenes:FILM.scenes||[],music:FILM.music||null,samples:FILM.samples||0}})();
// how far the picture moves while the shutter is open decides how many samples are needed
window.shoot=async(f,o)=>{const fps=FILM.fps||60; S.frame(f/fps,{n:o.n,shutter:(FILM.shutter||1)/fps,seed:f,up:false}); const b=S.pixels(new Uint8Array(S.W*S.H*4));
const r=await fetch('/frame/'+f,{method:'POST',body:b}); return r.ok};
// the whole film, encoded on the graphics card inside the browser: only the finished video leaves it
window.film=async(a,b,o)=>{const fps=FILM.fps||60, sh=(FILM.shutter||1)/fps; let out=[],bad=null,sent=Promise.resolve(),seen=[];
const post=()=>{const c=out;out=[];if(c.length)sent=sent.then(()=>fetch('/video',{method:'POST',body:new Blob(c)}))};
const enc=new VideoEncoder({output:c=>{const d=new Uint8Array(c.byteLength);c.copyTo(d);out.push(d)},error:e=>bad=e});
enc.configure({codec:'hvc1.1.6.L153.B0',width:S.W,height:S.H,framerate:fps,bitrateMode:'quantizer',hardwareAcceleration:'prefer-hardware',hevc:{format:'annexb'}});
const cv=document.getElementById('c'); for(let f=a;f<b;f++){const v=S.speed(f/fps,sh),n=Math.round(Math.min(o.max,Math.max(o.min,v/2.5)));seen.push(n);S.frame(f/fps,{n,shutter:sh,seed:f});
const p=new VideoFrame(cv,{timestamp:Math.round(f*1e6/fps),duration:Math.round(1e6/fps)});enc.encode(p,{keyFrame:(f-a)%fps===0,hevc:{quantizer:o.q}});p.close();
if(bad)throw bad;while(enc.encodeQueueSize>4)await new Promise(r=>setTimeout(r,1));if(out.length>40)post()}
await enc.flush();if(bad)throw bad;post();await sent;return seen};
</script>"""


def faults(page, errors):
    """Collect what goes wrong in a page, with the file and the line."""
    c = page.context.new_cdp_session(page)

    def thrown(e):
        d = e['exceptionDetails']
        x = d.get('exception', {}).get('description', d.get('text', '')).split('\n    at ')
        at = next((f"{f['url'].rsplit('/', 1)[-1]}:{f['lineNumber'] + 1}" for f in d.get('stackTrace', {}).get('callFrames', []) if not f['url'].endswith(('film.js', 'glass.js', 'open.js'))), f"{d.get('url', '').rsplit('/', 1)[-1]}:{d['lineNumber'] + 1}")
        errors.append(f'{x[0][:900]} (at {at})')
    c.on('Runtime.exceptionThrown', thrown)
    c.send('Runtime.enable')
    page.on('console', lambda m: errors.append(m.text[:900]) if m.type == 'error' else None)


def _slot():
    """A browser folder of our own that nobody else uses now. The graphics driver's compiled shaders stay in it, so glass that took ten seconds the first time is there at once."""
    root = Path(tempfile.gettempdir()) / 'motionk_browser'
    for k in range(12):
        d = root / str(k)
        new = not d.exists()
        d.mkdir(parents=True, exist_ok=True)
        lock = open(d / 'in_use', 'a+b')
        try:
            if os.name == 'nt':
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock.close()
            continue
        if new and k:
            try:
                shutil.copytree(root / '0' / 'Default' / 'GPUCache', d / 'Default' / 'GPUCache')
            except (OSError, shutil.Error):
                pass
        return str(d), lock
    return tempfile.mkdtemp(prefix='motionk_'), None


class Film:
    """A film opened in a hidden browser on the graphics card."""

    def __init__(self, path, gl='d3d11', scale=1):
        self.path = Path(path).resolve()
        self.sink = None
        film = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'
            rbufsize = 0                                       # a frame is 8 MB: take it straight from the socket

            def setup(self):
                self.request.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 24)
                self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                super().setup()

            def log_message(self, *a):
                pass

            def reply(self, body, kind='text/html'):
                self.send_response(200)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                p = self.path.split('?')[0]
                if p == '/':
                    return self.reply(PAGE.replace('%s', film.path.name).encode())
                f = HERE / p[1:] if p in ('/film.js', '/glass.js', '/open.js') else film.path.parent / p.removeprefix('/scene/')
                if not f.resolve().is_relative_to(film.path.parent) and f.parent != HERE or not f.is_file():
                    return self.send_error(404)
                self.reply(f.read_bytes(), {'.js': 'text/javascript', '.png': 'image/png', '.jpg': 'image/jpeg', '.svg': 'image/svg+xml'}.get(f.suffix, 'application/octet-stream'))

            def do_POST(self):
                n = int(self.headers['Content-Length'])
                buf = bytearray(n)
                m, at = memoryview(buf), 0
                while at < n:
                    at += self.connection.recv_into(m[at:])
                film.sink(int(self.path.rsplit('/', 1)[1]) if self.path.startswith('/frame/') else -1, buf)
                self.reply(b'ok', 'text/plain')

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        from playwright.sync_api import sync_playwright
        self.pw = sync_playwright().start()
        folder, self.lock = _slot()
        self.browser = self.pw.chromium.launch_persistent_context(folder, headless=True, no_viewport=True, args=[f'--use-angle={gl}', '--ignore-gpu-blocklist', '--enable-gpu', '--disk-cache-size=1'])
        self.page = self.browser.pages[0] if self.browser.pages else self.browser.new_page()
        self.errors = []
        faults(self.page, self.errors)
        self.scale = scale
        try:
            self.again()
        except Exception:
            self.close()
            raise

    def again(self):
        """Read the scene from disk once more, in the browser that is already warm: shaders it has seen before cost nothing now."""
        self.errors.clear()
        try:
            self.page.goto(f'http://127.0.0.1:{self.server.server_port}/?k={self.scale}', timeout=240000)
            self.info = self.page.evaluate('window.ready')
        except Exception as e:
            raise RuntimeError(f'the film does not start: {self.errors or e}') from None
        self.w, self.h, self.fps = self.info['w'], self.info['h'], self.info['fps']
        self.W, self.H = self.info['W'], self.info['H']            # what is really drawn
        self.frames = round(self.info['dur'] * self.fps)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def close(self):
        self.browser.close()
        self.pw.stop()
        self.server.shutdown()
        if self.lock:
            self.lock.close()

    def pictures(self, frames, n=24):
        """The frames as arrays, height x width x 3 (RGB)."""
        got = {}
        self.sink = lambda f, b: got.__setitem__(f, np.frombuffer(b, np.uint8).reshape(self.H, self.W, 4)[:, :, :3].copy())
        for f in frames:
            self.page.evaluate('([f,n])=>shoot(f,{n})', [int(f), n])
        return [got[int(f)] for f in frames]

    def sheet(self, out, t0, t1, dt, cols=5, width=480, n=12):
        from PIL import Image, ImageDraw
        ts = np.arange(t0, t1 - 1e-6, dt)
        h = round(width * self.h / self.w)
        im = Image.new('RGB', (cols * (width + 3), math.ceil(len(ts) / cols) * (h + 3)), '#333')
        for i, (t, p) in enumerate(zip(ts, self.pictures([round(t * self.fps) for t in ts], n))):
            q = Image.fromarray(p).resize((width, h), Image.LANCZOS)
            ImageDraw.Draw(q).text((5, 3), f'{t:.2f}', fill='#e00')
            im.paste(q, (i % cols * (width + 3), i // cols * (h + 3)))
        im.save(out)

    def video(self, out, sound=None, least=20, most=96, first=0, last=None, quality=14):
        """Render to H.264. The number of samples per frame follows the fastest movement in it. Returns the seconds it took."""
        t0 = time.time()
        raw = Path(out).with_suffix('.h265')
        with open(raw, 'wb') as fh:
            self.sink = lambda f, b: fh.write(b)
            self.samples = self.page.evaluate('([a,b,o])=>film(a,b,o)', [first, self.frames if last is None else last, {'min': least, 'max': most, 'q': 10}])
        cmd = ['ffmpeg', '-y', '-loglevel', 'error', '-r', str(self.fps), '-i', str(raw)] + (['-i', str(sound)] if sound else [])
        subprocess.run(cmd + ['-vf', 'scale=in_color_matrix=bt709:in_range=pc:out_color_matrix=bt709:out_range=tv,format=yuv420p', '-c:v', 'h264_nvenc', '-preset', 'p6', '-tune', 'hq', '-rc', 'vbr', '-cq', str(quality), '-b:v', '0', '-spatial-aq', '1', '-temporal-aq', '1',
                              '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709', '-color_range', 'tv'] + (['-c:a', 'aac', '-b:a', '320k', '-shortest'] if sound else []) + ['-movflags', '+faststart', str(out)], check=True)
        raw.unlink()
        return time.time() - t0

    def tracks(self):
        """Where every named layer was on screen: {name: [[t, x0, y0, x1, y1, opacity], ...]}."""
        return self.page.evaluate('dur=>{S.track={};for(let t=0;t<dur;t+=1/15)S.frame(t,{n:1});const r=S.track;S.track=null;return r}', self.info['dur'])


def main(argv=None):
    a = argparse.ArgumentParser()
    a.add_argument('film')
    a.add_argument('out')
    a.add_argument('--sheet', nargs=3, type=float, metavar=('FROM', 'TO', 'STEP'))
    a.add_argument('--cols', type=int, default=5)
    a.add_argument('--width', type=int, default=480)
    a.add_argument('--samples', type=int, default=0)
    q = a.parse_args(argv)
    with Film(q.film) as f:
        if q.sheet:
            f.sheet(q.out, *q.sheet, cols=q.cols, width=q.width, n=q.samples or 12)
        else:
            s = f.video(q.out)
            print(f'{f.frames} frames in {s:.0f} s')
        if f.errors:
            print('\n'.join(f.errors[:5]))


if __name__ == '__main__':
    sys.exit(main())
