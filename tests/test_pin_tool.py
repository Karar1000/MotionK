"""Tests for the MotionK local web Pin Tool (P8)."""
import json
import os
import sys
import threading
import urllib.request

import cv2
import numpy as np
import trimesh

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from motiontrack.pin_tool import create_server


def _make_tiny_shot(tmp_path):
    """Create a minimal 3-frame shot config + box mesh + blank frames for fast Pin Tool testing."""
    W, H = 320, 180
    Fn = 3

    # Simple watertight box centered at origin
    tm = trimesh.creation.box(extents=(0.2, 0.3, 0.1))
    obj_path = tmp_path / 'box.obj'
    with open(obj_path, 'w', encoding='utf-8') as fh:
        for x, y, z in tm.vertices:
            fh.write(f'v {x:.6f} {y:.6f} {z:.6f}\n')
        for a, b, c in tm.faces:
            fh.write(f'f {a + 1} {b + 1} {c + 1}\n')

    pid_path = tmp_path / 'part_ids.npy'
    np.save(pid_path, np.zeros(len(tm.vertices), dtype=np.int32))

    # Stationary GL camera at z = +2.0 looking down -Z; object at origin
    C = np.repeat(np.eye(4)[None], Fn, 0)
    C[:, 3, :3] = [0.0, 0.0, 2.0]
    M_obj = np.repeat(np.eye(4)[None], Fn, 0)
    npz_path = tmp_path / 'poses.npz'
    np.savez(npz_path, C=C, box=M_obj)

    for f in range(Fn):
        img = np.full((H, W, 3), 120, dtype=np.uint8)
        cv2.imwrite(str(tmp_path / f'f{f:03d}.png'), img)

    cfg = {
        'frames': [0, Fn - 1],
        'fps': 24,
        'footage': {'pattern': str(tmp_path / 'f{f:03d}.png')},
        'work_size': [W, H],
        'cache': str(tmp_path / 'cache'),
        'camera': {'npz': str(npz_path), 'key': 'C', 'tan_half': [0.25, 0.25 * H / W]},
        'mesh': {'obj': str(obj_path), 'part_ids': str(pid_path)},
        'objects': [
            {'name': 'box', 'part': 0, 'init': {'npz': str(npz_path), 'key': 'box'}, 'scale_from_frame': 0}
        ],
        'out': {'motion': str(tmp_path / 'motion.json')},
    }
    cfg_path = tmp_path / 'shot.json'
    cfg_path.write_text(json.dumps(cfg, indent=1), encoding='utf-8')
    return cfg_path


def _http_json(url, method='GET', body=None, headers=None):
    data = json.dumps(body).encode('utf-8') if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None or method in ('POST', 'DELETE'):
        req.add_header('Content-Type', 'application/json')
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=5) as resp:
        return resp.status, json.loads(resp.read().decode('utf-8'))


def test_pin_tool_http_workflow(tmp_path):
    """Verify UI serving, info, mesh payload, raycast, frame PNG overlay, pin CRUD, and config save."""
    cfg_path = _make_tiny_shot(tmp_path)
    srv, _ = create_server(str(cfg_path), host='127.0.0.1', port=0)
    port = srv.server_address[1]
    base = f'http://127.0.0.1:{port}'
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    try:
        # 1. Serve HTML UI
        with urllib.request.urlopen(f'{base}/', timeout=5) as resp:
            assert resp.status == 200
            html = resp.read().decode('utf-8')
            assert 'MotionK Pin Tool' in html

        # 2. Info
        code, info = _http_json(f'{base}/api/info')
        assert code == 200
        assert info['frames'] == [0, 1, 2]
        assert info['objects'] == ['box']
        assert info['work_size'] == [320, 180]

        # 3. Mesh payload
        code, mesh = _http_json(f'{base}/api/mesh/box')
        assert code == 200
        assert len(mesh['vertices']) == 8
        assert len(mesh['edges']) > 0

        # 4. Raycast center pixel -> hits front face of box at z = +0.05
        code, rc = _http_json(f'{base}/api/raycast', method='POST', body={
            'object': 'box', 'frame': 0, 'uv': [160.0, 90.0],
        })
        assert code == 200
        assert rc['hit'] is True
        assert abs(rc['X'][2] - 0.05) < 1e-3

        # 5. Add two pins, delete the first, save to config JSON
        code, r1 = _http_json(f'{base}/api/pins', method='POST', body={
            'object': 'box', 'frame': 0, 'uv': [160.0, 90.0], 'X': rc['X'], 'sigma': 1.0,
        })
        assert code == 200 and len(r1['pins']['box']) == 1

        code, r2 = _http_json(f'{base}/api/pins', method='POST', body={
            'object': 'box', 'frame': 2, 'uv': [165.0, 92.0], 'X': [0.01, 0.02, 0.05], 'sigma': 1.5,
        })
        assert code == 200 and len(r2['pins']['box']) == 2

        code, rdel = _http_json(f'{base}/api/pins/box/0', method='DELETE')
        assert code == 200 and len(rdel['pins']['box']) == 1
        assert rdel['pins']['box'][0]['frame'] == 2

        # 6. Frame PNG with overlay renders cleanly
        with urllib.request.urlopen(f'{base}/api/frame/2?overlay=1&obj=box', timeout=5) as resp:
            assert resp.status == 200
            png = resp.read()
            arr = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
            assert arr is not None and arr.shape == (180, 320, 3)

        # 7. Save pins back to shot config JSON
        code, rsave = _http_json(f'{base}/api/save', method='POST', body={})
        assert code == 200
        saved_cfg = json.loads(cfg_path.read_text(encoding='utf-8'))
        assert len(saved_cfg['objects'][0]['pins']) == 1
        assert saved_cfg['objects'][0]['pins'][0]['frame'] == 2
        assert saved_cfg['objects'][0]['pins'][0]['uv'] == [165.0, 92.0]
        assert saved_cfg['objects'][0]['pins'][0]['source'] == 'pin_tool'
    finally:
        srv.shutdown()
        srv.server_close()


def test_pin_tool_safety_and_readonly(tmp_path):
    """Verify loopback-only host enforcement and read-only overlay mode (403 on mutations)."""
    import pytest

    cfg_path = _make_tiny_shot(tmp_path)
    with pytest.raises(ValueError, match='loopback'):
        create_server(str(cfg_path), host='0.0.0.0', port=0)

    srv, _ = create_server(str(cfg_path), host='127.0.0.1', port=0, read_only=True)
    port = srv.server_address[1]
    base = f'http://127.0.0.1:{port}'
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        code, info = _http_json(f'{base}/api/info')
        assert code == 200 and info['read_only'] is True

        # Frame overlay scrubbing still works in read-only mode
        with urllib.request.urlopen(f'{base}/api/frame/0?overlay=1', timeout=5) as resp:
            assert resp.status == 200

        # Mutating endpoints return 403
        for path, body in (('/api/pins', {'object': 'box', 'frame': 0, 'uv': [0, 0], 'X': [0, 0, 0]}),
                           ('/api/save', {}),
                           ('/api/resolve', {})):
            with pytest.raises(urllib.error.HTTPError) as exc:
                _http_json(f'{base}{path}', method='POST', body=body)
            assert exc.value.code == 403
    finally:
        srv.shutdown()
        srv.server_close()


def test_pin_tool_dns_rebinding_and_csrf_guards(tmp_path):
    """Verify Host header (DNS rebinding), Origin header, and Content-Type guards return 403."""
    import http.client
    import pytest

    cfg_path = _make_tiny_shot(tmp_path)
    srv, _ = create_server(str(cfg_path), host='127.0.0.1', port=0, read_only=False)
    port = srv.server_address[1]
    base = f'http://127.0.0.1:{port}'
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        # 1. DNS rebinding: bad Host header -> 403
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
        conn.request('GET', '/api/info', headers={'Host': 'evil.example:8765'})
        assert conn.getresponse().status == 403
        conn.close()

        # 2. Cross-site POST with evil Origin -> 403
        with pytest.raises(urllib.error.HTTPError) as exc:
            _http_json(f'{base}/api/save', method='POST', body={}, headers={'Origin': 'http://evil.example'})
        assert exc.value.code == 403

        # 3. Simple cross-site POST with Content-Type: text/plain -> 403
        req = urllib.request.Request(f'{base}/api/save', data=b'{}', method='POST')
        req.add_header('Content-Type', 'text/plain')
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req, timeout=5)
        assert exc.value.code == 403
    finally:
        srv.shutdown()
        srv.server_close()
