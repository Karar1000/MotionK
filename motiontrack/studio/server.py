"""The Studio page's local server. Loopback only, standard library only, one server for every session."""
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .store import HUMAN_TYPES, ROOT, Session, _read, sessions_root

PORT = int(os.environ.get('MOTIONK_STUDIO_PORT') or 8767)
HTML = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'ui.html')


def alive(pid, since=None):
    """Is this process running? (os.kill(pid, 0) sends Ctrl+C on Windows, so it cannot be used there.)
    since: when we started it. Windows soon gives a finished job's number to some other program."""
    if not pid:
        return False
    if os.name != 'nt':
        try:
            os.kill(int(pid), 0)
            return True
        except OSError:
            return False
    import ctypes
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, int(pid))
    if not h:
        return False
    code = ctypes.c_ulong()
    k.GetExitCodeProcess(h, ctypes.byref(code))
    t = (ctypes.c_ulonglong * 4)()
    k.GetProcessTimes(h, *(ctypes.byref(t, 8 * n) for n in range(4)))
    k.CloseHandle(h)
    return code.value == 259 and (since is None or t[0] / 1e7 - 11644473600 < since + 1)


def running(s):
    """The session's job, if one is still at work."""
    job = _read(os.path.join(s.dir, 'job.json'))
    return job if job and alive(job['pid'], job.get('started')) else None


def listening(s):
    """Is an agent inside `wait` right now?"""
    return (_read(os.path.join(s.dir, 'listening.json')) or {}).get('until', 0) > time.time()


def human_event(s, d):
    """Check what the page sent and add it to the log. The page is local, but the log steers an agent."""
    kind = d.get('type')
    if kind not in HUMAN_TYPES:
        raise ValueError(f'unknown event {kind!r}')
    W, H, out = s.meta['W'], s.meta['H'], {}
    text = str(d.get('text') or '').strip()[:4000]
    if text:
        out['text'] = text
    if kind in ('note', 'check', 'ignore'):
        out['frame'] = int(d['frame'])
        if out['frame'] not in s.meta['frames']:
            raise ValueError('no such frame')
    if kind in ('note', 'check'):
        x, y = (float(v) for v in d['xy'])
        out['xy'] = [round(min(max(x, 0), W), 1), round(min(max(y, 0), H), 1)]
    if kind == 'check':
        if d.get('verdict') not in ('sticks', 'slides'):
            raise ValueError('verdict must be sticks or slides')
        out['verdict'] = d['verdict']
    if kind == 'note' and s.web and d.get('el') is not None:      # say which element, not only where
        out['element'] = s.take(d.get('take'))['names'][str(int(d['el']))]
    if kind in ('check', 'approve'):
        out['take'] = int(d['take'])
        s.take(out['take'])
    if kind == 'ignore':
        x0, y0, x1, y1 = (float(v) for v in d['box'])
        box = [max(0, min(x0, x1)), max(0, min(y0, y1)), min(W, max(x0, x1)), min(H, max(y0, y1))]
        if box[2] - box[0] < 4 or box[3] - box[1] < 4:
            raise ValueError('the area is too small')
        out['box'] = [round(v, 1) for v in box]
    if kind == 'unignore':
        out['target'] = int(d['target'])
    if kind == 'lens':
        out['mm'] = None if d.get('mm') in (None, '') else float(d['mm'])
        if out['mm'] is not None and not 4 <= out['mm'] <= 2000:
            raise ValueError('a lens is between 4 and 2000 mm')
    if kind == 'answer':
        out['to'] = int(d['to'])
        if d.get('option'):
            out['option'] = str(d['option'])[:200]
    if kind in ('say', 'note') and not text or kind == 'answer' and not text and 'option' not in out:
        raise ValueError('nothing to send')
    return s.add('human', kind, **out)


def web_address(text):
    """What a person types -> the address to open. 'example.com' and 'localhost:3000' are fine."""
    text = str(text or '').strip()
    if not re.match(r'[a-z][a-z0-9+.-]*://', text, re.I):
        text = ('http://' if re.match(r'(localhost|127\.0\.0\.1)([:/]|$)', text, re.I) else 'https://') + text
    try:
        u = urlparse(text)
        host, _ = u.hostname or '', u.port
    except ValueError:
        host = ''
    if not host or re.search(r'\s', text) or len(text) > 2000 or u.scheme not in ('http', 'https') or '.' not in host and host != 'localhost':
        raise ValueError('That is not a web address. It looks like example.com.')
    if u.username or u.password:
        raise ValueError('Leave the name and password out of the address: it is saved with the recording.')
    return text


def add_site(d):
    """A website the person added on the page: a session of its own, recorded at once."""
    from . import tools                                  # it needs this module too
    opts = {k: kind(d[k]) for k, kind in (('seconds', float), ('scroll', int), ('start', float)) if d.get(k) not in (None, '')}
    url = web_address(d.get('url'))
    tools.check_recording(**opts)                        # before anything is written
    s = Session.create(url)
    tools.recreate_site(dict(session=s.id, **opts))
    return dict(session=s.id)


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *a):
        pass

    def _send(self, body, ctype='application/json', code=200, cache='no-store'):
        if not isinstance(body, bytes):
            body = json.dumps(body, separators=(',', ':')).encode()
        self.send_response(code)
        for k, v in (('Content-Type', ctype), ('Content-Length', len(body)), ('Cache-Control', cache),
                     ('X-Content-Type-Options', 'nosniff')):
            self.send_header(k, str(v))
        self.end_headers()
        self.wfile.write(body)

    def _local(self, write=False):
        """Only this page may talk to us: refuse other hosts (DNS rebinding) and other sites' posts."""
        port = self.server.server_address[1]
        hosts = {f'127.0.0.1:{port}', f'localhost:{port}'}
        ok = (self.headers.get('Host') or '').lower() in hosts
        if ok and write:
            origin = (self.headers.get('Origin') or '').lower()
            ok = (not origin or origin in {f'http://{h}' for h in hosts}) and \
                (self.headers.get('Content-Type') or '').split(';')[0].strip().lower() == 'application/json'
        if not ok:
            self.close_connection = True
            self._send({'error': 'forbidden'}, code=403)
        return ok

    def do_GET(self):
        if not self._local():
            return
        u = urlparse(self.path)
        try:
            if u.path == '/':
                with open(HTML, 'rb') as f:
                    return self._send(f.read(), 'text/html; charset=utf-8')
            if u.path == '/api/ping':
                return self._send({'motionk_studio': 1, 'root': sessions_root()})
            if u.path == '/api/sessions':
                got = []
                for sid in (os.listdir(sessions_root()) if os.path.isdir(sessions_root()) else []):
                    m = _read(os.path.join(sessions_root(), sid, 'session.json'))
                    if m:
                        got.append(dict(id=sid, title=m['title'], created=m['created']))
                return self._send(sorted(got, key=lambda g: -g['created']))
            m = re.fullmatch(r'/api/s/([a-z0-9-]+)/take/(\d+)/(original|ours)/(\d+)', u.path)
            if m:
                s = Session(m[1])
                path = os.path.join(s.dir, s.take(int(m[2]))['folder'], m[3], f'{int(m[4])}.jpg')
                if not os.path.isfile(path):
                    return self._send({'error': 'no such frame'}, code=404)
                with open(path, 'rb') as f:
                    return self._send(f.read(), 'image/jpeg', cache='max-age=86400')
            m = re.fullmatch(r'/api/s/([a-z0-9-]+)(?:/(take|frame)/(\d+))?', u.path)
            if not m:
                return self._send({'error': 'not found'}, code=404)
            s = Session(m[1])
            if m[2] == 'frame':
                return self._send(s.jpeg(int(m[3])), 'image/jpeg', cache='max-age=86400')
            if m[2] == 'take':
                return self._send(s.take(int(m[3])))
            ev, after = s.events(), int(parse_qs(u.query).get('after', ['0'])[0])
            meta = {k: s.meta[k] for k in ('id', 'title', 'frames', 'W', 'H')}
            meta['web'] = s.web
            return self._send(dict(meta=meta, fps=s.meta['source']['fps'], events=ev[after:], takes=s.takes(),
                                   steer=s.steer(ev), question=s.question(ev), job=bool(running(s)),
                                   listening=listening(s)))
        except KeyError as e:
            self._send({'error': str(e.args[0])}, code=404)
        except (BrokenPipeError, ConnectionError):
            pass
        except Exception as e:
            self._send({'error': f'{type(e).__name__}: {e}'}, code=400)

    def do_POST(self):
        if not self._local(write=True):
            return
        try:
            n = int(self.headers.get('Content-Length') or 0)
            if n > 100_000:
                self.close_connection = True
                return self._send({'error': 'too large'}, code=413)
            d = json.loads(self.rfile.read(n))
            if urlparse(self.path).path == '/api/sites':
                return self._send(add_site(d))
            m = re.fullmatch(r'/api/s/([a-z0-9-]+)/event', urlparse(self.path).path)
            if not m:
                return self._send({'error': 'not found'}, code=404)
            self._send(human_event(Session(m[1]), d))
        except Exception as e:
            self._send({'error': f'{type(e).__name__}: {e}'}, code=400)


def make_server(port=PORT):
    return ThreadingHTTPServer(('127.0.0.1', port), Handler)


def ping(port=PORT):
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/ping', timeout=1) as r:
            return json.load(r)
    except Exception:
        return None


def ensure(port=PORT):
    """The page's address, starting the server in the background if it is not up yet."""
    for k in range(60):
        got = ping(port)
        if got and got.get('motionk_studio'):
            if got['root'] != sessions_root():
                raise RuntimeError(f"another Studio on port {port} shows {got['root']}; set MOTIONK_STUDIO_PORT")
            return f'http://127.0.0.1:{port}'
        if k == 0:
            flags = dict(creationflags=0x00000008 | 0x00000200) if os.name == 'nt' else dict(start_new_session=True)
            subprocess.Popen([sys.executable, '-m', 'motiontrack.studio', 'serve', '--port', str(port)], cwd=ROOT,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags)
        time.sleep(0.15)
    raise RuntimeError(f'the Studio page did not start on port {port}')
