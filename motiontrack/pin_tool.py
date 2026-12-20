"""Local web Pin Tool for MotionK (P8): click a frame point and a mesh point, scrub, re-solve.

Usage:
    python -m motiontrack.pin_tool configs/<shot>.json [--port 8765]

Uses the exact pin format read by track3d.py and motiontrack/solve/scene.py:
    {"frame": <int>, "uv": [u, v], "X": [x, y, z], "sigma": 1.0}
"""
import argparse
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from motiontrack import motion_io
from motiontrack.camera import Camera, project, rodrigues
from motiontrack.frames import FrameSource
from motiontrack.mesh import MeshObject, load_obj

HTML_PATH = os.path.join(HERE, 'pin_tool.html')


class PinToolSession:
    """In-memory shot state for the Pin Tool: frames, meshes, poses, pins, save, and re-solve."""

    def __init__(self, cfg_path, read_only=False):
        self.cfg_path = os.path.abspath(cfg_path)
        self.base = os.path.dirname(self.cfg_path)
        self.read_only = bool(read_only)
        self.cfg = json.load(open(self.cfg_path, 'r', encoding='utf-8'))
        self._lock = threading.Lock()
        self._resolve_proc = None
        self._resolve_status = {'state': 'idle', 'returncode': None, 'message': ''}

        f0, f1 = self.cfg['frames']
        self.frames = list(range(int(f0), int(f1) + 1))
        self.W, self.H = [int(v) for v in self.cfg['work_size']]
        cache = self._P(self.cfg.get('cache', 'cache'))
        os.makedirs(cache, exist_ok=True)

        fc = self.cfg['footage']
        self.fs = FrameSource(
            self.frames,
            pattern=self._P(fc['pattern']) if 'pattern' in fc else None,
            video=self._P(fc['video']) if 'video' in fc else None,
            video_offset=fc.get('offset', 0),
            size=(self.W, self.H),
            cache_dir=cache,
        )

        cc = self.cfg['camera']
        C = np.load(self._P(cc['npz']))[cc['key']]
        self.cam = Camera.from_gl_rows(C, self.W, self.H, *cc['tan_half'])

        V, Fc = load_obj(self._P(self.cfg['mesh']['obj']))
        pid = np.load(self._P(self.cfg['mesh']['part_ids']))

        self.objs = {}
        self.poses = {}   # name -> (rv (F,3), tv (F,3))
        self.pins = {}    # name -> list of pin dicts
        for oc in self.cfg['objects']:
            name = oc['name']
            fsel = (pid[Fc] == oc['part']).all(1)
            Mi = np.load(self._P(oc['init']['npz']))[oc['init']['key']]
            sref = float(np.cbrt(np.linalg.det(Mi[self.frames.index(oc.get('scale_from_frame', f0))][:3, :3])))
            if 'scale' in oc:
                sref = float(oc['scale'])
            ob = MeshObject(name, V, Fc[fsel], scale=sref)
            self.objs[name] = ob
            self.pins[name] = [dict(p) for p in oc.get('pins', [])]

        self.has_solve = False
        self.reload_poses()

    def _P(self, p):
        return p if os.path.isabs(p) else os.path.normpath(os.path.join(self.base, p))

    def reload_poses(self):
        """Load solved poses from out.motion if present, otherwise fall back to init guess poses."""
        motion_path = None
        if 'out' in self.cfg and 'motion' in self.cfg['out']:
            motion_path = self._P(self.cfg['out']['motion'])

        doc = None
        if motion_path and os.path.isfile(motion_path):
            try:
                doc = motion_io.load(motion_path)
            except Exception:
                doc = None

        Fn = len(self.frames)
        self.has_solve = doc is not None
        for oc in self.cfg['objects']:
            name = oc['name']
            ob = self.objs[name]
            if doc is not None and name in doc.get('objects', {}):
                rows = np.asarray(doc['objects'][name]['world_rows'], dtype=np.float64).reshape(-1, 4, 4)
            else:
                rows = np.load(self._P(oc['init']['npz']))[oc['init']['key']]
            rv = np.zeros((Fn, 3), dtype=np.float64)
            tv = np.zeros((Fn, 3), dtype=np.float64)
            for i in range(Fn):
                r, t, si = self.cam.pose_from_world_rows(i, rows[i])
                rv[i] = r
                tv[i] = t * (ob.scale / si)
            self.poses[name] = (rv, tv)

    def info(self):
        return {
            'config': os.path.basename(self.cfg_path),
            'frames': self.frames,
            'work_size': [self.W, self.H],
            'objects': list(self.objs.keys()),
            'pins': self.pins,
            'has_solve': self.has_solve,
            'read_only': self.read_only,
            'resolve': self.resolve_status(),
        }

    def render_frame_png(self, frame_num, overlay=True, obj_name=None):
        """Render work-resolution PNG bytes for frame `frame_num` with optional wireframe & pin overlay."""
        fi = self.frames.index(int(frame_num))
        rgb = self.fs.rgb(int(frame_num))
        img = rgb[:, :, ::-1].copy()  # BGR for cv2

        if overlay:
            targets = [obj_name] if (obj_name and obj_name in self.objs) else list(self.objs.keys())
            K = self.cam.K[fi]
            for name in targets:
                ob = self.objs[name]
                rv, tv = self.poses[name]
                # Draw crisp object silhouette contour
                mask = ob.mask(K, rv[fi], tv[fi], self.W, self.H)
                contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
                cv2.drawContours(img, contours, -1, (255, 220, 40), 1, cv2.LINE_AA)

                # Draw pins on this frame: green target uv, magenta projected X, white residual line
                Rc = rodrigues(rv[fi])
                for idx, pn in enumerate(self.pins.get(name, [])):
                    if int(pn['frame']) != int(frame_num):
                        continue
                    u, v = [int(round(c)) for c in pn['uv']]
                    X = np.asarray(pn['X'], dtype=np.float64)[None] * ob.scale
                    p_uv, _ = project(K, Rc, tv[fi], X)
                    px, py = int(round(p_uv[0, 0])), int(round(p_uv[0, 1]))
                    cv2.line(img, (u, v), (px, py), (255, 255, 255), 1, cv2.LINE_AA)
                    cv2.circle(img, (px, py), 5, (255, 80, 220), 2, cv2.LINE_AA)
                    cv2.drawMarker(img, (u, v), (60, 240, 100), cv2.MARKER_CROSS, 12, 2, cv2.LINE_AA)
                    cv2.putText(img, f'#{idx}', (u + 7, v - 7), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (60, 240, 100), 1, cv2.LINE_AA)

        ok, buf = cv2.imencode('.png', img)
        if not ok:
            raise RuntimeError('Failed to encode PNG')
        return buf.tobytes()

    def mesh_payload(self, obj_name, max_edges=4000):
        """Return object-space vertices and wireframe edges for the interactive 3D mesh picker."""
        ob = self.objs[obj_name]
        V = ob.V
        E = ob._E
        if len(E) > max_edges:
            step = max(1, len(E) // max_edges)
            E = E[::step]
        center = V.mean(axis=0)
        radius = float(np.linalg.norm(V - center, axis=1).max()) or 1.0
        return {
            'object': obj_name,
            'center': center.tolist(),
            'radius': radius,
            'vertices': np.round(V, 5).tolist(),
            'edges': E.astype(int).tolist(),
        }

    def raycast_uv(self, obj_name, frame_num, uv):
        """Raycast a 2D frame click (u, v) onto obj_name at frame_num -> object-space X."""
        fi = self.frames.index(int(frame_num))
        ob = self.objs[obj_name]
        rv, tv = self.poses[obj_name]
        X, Nn = ob.raycast(self.cam.K[fi], rv[fi], tv[fi], np.asarray([uv], dtype=np.float64))
        if not np.isfinite(X[0, 0]):
            return {'hit': False, 'X': None, 'N': None}
        return {'hit': True, 'X': [float(v) for v in X[0]], 'N': [float(v) for v in Nn[0]]}

    def add_pin(self, obj_name, frame_num, uv, X, sigma=1.0):
        if obj_name not in self.pins:
            raise KeyError(f'Unknown object: {obj_name}')
        pin = {
            'frame': int(frame_num),
            'uv': [float(uv[0]), float(uv[1])],
            'X': [float(X[0]), float(X[1]), float(X[2])],
            'sigma': float(sigma),
            'source': 'pin_tool',
        }
        with self._lock:
            self.pins[obj_name].append(pin)
        return pin

    def delete_pin(self, obj_name, idx):
        with self._lock:
            removed = self.pins[obj_name].pop(int(idx))
        return removed

    def save_config(self):
        """Persist current pins back into the shot config JSON file."""
        with self._lock:
            for oc in self.cfg['objects']:
                name = oc['name']
                if self.pins.get(name):
                    oc['pins'] = [dict(p) for p in self.pins[name]]
                else:
                    oc.pop('pins', None)
            with open(self.cfg_path, 'w', encoding='utf-8') as fh:
                json.dump(self.cfg, fh, indent=1)
        return {'saved': self.cfg_path, 'pins': self.pins}

    def resolve_status(self):
        with self._lock:
            return dict(self._resolve_status)

    def start_resolve(self):
        """Save pins and launch track3d.py --stage solve in a background thread."""
        with self._lock:
            if self._resolve_status['state'] == 'running':
                return {'started': False, 'status': dict(self._resolve_status)}
            self._resolve_status = {'state': 'running', 'returncode': None, 'message': 'Solving...'}
        self.save_config()

        def _worker():
            try:
                res = subprocess.run(
                    [sys.executable, os.path.join(ROOT, 'track3d.py'), self.cfg_path, '--stage', 'solve'],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                )
                if res.returncode == 0:
                    self.reload_poses()
                    msg = 'Solve finished; poses reloaded.'
                else:
                    msg = (res.stderr or res.stdout or 'Solve failed')[-400:]
                with self._lock:
                    self._resolve_status = {
                        'state': 'done' if res.returncode == 0 else 'error',
                        'returncode': res.returncode,
                        'message': msg,
                    }
            except Exception as exc:
                with self._lock:
                    self._resolve_status = {'state': 'error', 'returncode': -1, 'message': str(exc)}

        threading.Thread(target=_worker, daemon=True).start()
        return {'started': True, 'status': self.resolve_status()}


def make_handler(session):
    html_bytes = Path(HTML_PATH).read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return  # quiet HTTP logs

        def _send_json(self, obj, code=200):
            data = json.dumps(obj).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _read_json(self):
            n = int(self.headers.get('Content-Length', '0'))
            return json.loads(self.rfile.read(n).decode('utf-8')) if n else {}

        def _allowed_hosts(self):
            port = self.server.server_address[1]
            return {f'127.0.0.1:{port}', f'localhost:{port}'}

        def _check_host(self):
            host = (self.headers.get('Host') or '').strip().lower()
            if host not in self._allowed_hosts():
                self._send_json({'error': f'forbidden host: {host!r}'}, 403)
                return False
            return True

        def _check_mutation_headers(self):
            if not self._check_host():
                return False
            port = self.server.server_address[1]
            allowed_origins = {f'http://127.0.0.1:{port}', f'http://localhost:{port}'}
            origin = (self.headers.get('Origin') or '').strip().lower()
            if origin and origin not in allowed_origins:
                self._send_json({'error': f'forbidden origin: {origin!r}'}, 403)
                return False
            ctype = (self.headers.get('Content-Type') or '').split(';', 1)[0].strip().lower()
            if ctype != 'application/json':
                self._send_json({'error': 'Content-Type must be application/json'}, 403)
                return False
            return True

        def do_GET(self):
            if not self._check_host():
                return
            u = urlparse(self.path)
            path = u.path
            qs = parse_qs(u.query)
            try:
                if path in ('/', '/index.html'):
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/html; charset=utf-8')
                    self.send_header('Content-Length', str(len(html_bytes)))
                    self.end_headers()
                    self.wfile.write(html_bytes)
                elif path == '/api/info':
                    self._send_json(session.info())
                elif path == '/api/status':
                    self._send_json(session.resolve_status())
                elif path.startswith('/api/frame/'):
                    f = int(path.split('/')[-1])
                    overlay = qs.get('overlay', ['1'])[0] != '0'
                    obj = qs.get('obj', [None])[0]
                    png = session.render_frame_png(f, overlay=overlay, obj_name=obj)
                    self.send_response(200)
                    self.send_header('Content-Type', 'image/png')
                    self.send_header('Content-Length', str(len(png)))
                    self.end_headers()
                    self.wfile.write(png)
                elif path.startswith('/api/mesh/'):
                    name = path.split('/')[-1]
                    self._send_json(session.mesh_payload(name))
                else:
                    self._send_json({'error': 'not found'}, 404)
            except Exception as exc:
                self._send_json({'error': str(exc)}, 400)

        def do_POST(self):
            if not self._check_mutation_headers():
                return
            path = urlparse(self.path).path
            try:
                body = self._read_json()
                if path == '/api/raycast':
                    res = session.raycast_uv(body['object'], body['frame'], body['uv'])
                    self._send_json(res)
                elif session.read_only and path in ('/api/pins', '/api/save', '/api/resolve'):
                    self._send_json({'error': 'read-only overlay mode'}, 403)
                elif path == '/api/pins':
                    pin = session.add_pin(body['object'], body['frame'], body['uv'], body['X'], body.get('sigma', 1.0))
                    self._send_json({'pin': pin, 'pins': session.pins})
                elif path == '/api/save':
                    self._send_json(session.save_config())
                elif path == '/api/resolve':
                    self._send_json(session.start_resolve())
                else:
                    self._send_json({'error': 'not found'}, 404)
            except Exception as exc:
                self._send_json({'error': str(exc)}, 400)

        def do_DELETE(self):
            if not self._check_mutation_headers():
                return
            u = urlparse(self.path)
            parts = [p for p in u.path.split('/') if p]
            try:
                if session.read_only:
                    self._send_json({'error': 'read-only overlay mode'}, 403)
                    return
                # DELETE /api/pins/<object>/<idx>
                if len(parts) == 4 and parts[0] == 'api' and parts[1] == 'pins':
                    removed = session.delete_pin(parts[2], int(parts[3]))
                    self._send_json({'removed': removed, 'pins': session.pins})
                else:
                    self._send_json({'error': 'not found'}, 404)
            except Exception as exc:
                self._send_json({'error': str(exc)}, 400)

    return Handler


def create_server(cfg_path, host='127.0.0.1', port=8765, read_only=False):
    if host not in ('127.0.0.1', 'localhost'):
        raise ValueError(f'Pin Tool must bind to loopback only (127.0.0.1), refused host={host!r}')
    session = PinToolSession(cfg_path, read_only=read_only)
    srv = ThreadingHTTPServer(('127.0.0.1', int(port)), make_handler(session))
    return srv, session


def main(argv=None):
    ap = argparse.ArgumentParser(description='MotionK local web Pin Tool (P8)')
    ap.add_argument('config', help='Shot config JSON (e.g. configs/beat3.json or cache/synth_procedural/run.json)')
    ap.add_argument('--port', type=int, default=8765, help='Localhost port (default: 8765)')
    ap.add_argument('--read-only', action='store_true', help='Overlay-only scrubbing mode (disables pin edits, save, and re-solve)')
    args = ap.parse_args(argv)

    srv, _ = create_server(args.config, host='127.0.0.1', port=args.port, read_only=args.read_only)
    actual_port = srv.server_address[1]
    mode = ' [read-only overlay]' if args.read_only else ''
    print(f'MotionK Pin Tool{mode} listening on http://127.0.0.1:{actual_port}  (Ctrl+C to stop)', flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
