"""End-to-end stdio JSON-RPC 2.0 MCP server tests for MotionK (P9)."""
import json
import os
import subprocess
import sys
import time

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))


def _rpc(proc, req):
    proc.stdin.write(json.dumps(req) + '\n')
    proc.stdin.flush()
    if 'id' not in req:
        return None
    line = proc.stdout.readline()
    assert line, f'MCP server closed stdout unexpectedly (stderr={proc.stderr.read()})'
    return json.loads(line)


def _spawn_server(env_extra=None):
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    return subprocess.Popen(
        [sys.executable, '-m', 'motiontrack.mcp_server'],
        cwd=ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )


def test_mcp_stdio_protocol_and_export_gsap(tmp_path):
    """Verify initialize, tools/list, check_environment, and end-to-end export_gsap over stdio."""
    proc = _spawn_server()
    try:
        r_init = _rpc(proc, {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})
        assert r_init['result']['serverInfo']['name'] == 'motionk'
        assert 'tools' in r_init['result']['capabilities']
        _rpc(proc, {'jsonrpc': '2.0', 'method': 'notifications/initialized'})
        r_ping = _rpc(proc, {'jsonrpc': '2.0', 'id': 2, 'method': 'ping'})
        assert r_ping['result'] == {}

        r_list = _rpc(proc, {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/list'})
        names = {t['name'] for t in r_list['result']['tools']}
        assert {
            'check_environment', 'track_clip', 'job_status', 'job_cancel',
            'record_website', 'analyse_website', 'export_gsap',
        } <= names

        r_env = _rpc(proc, {
            'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call',
            'params': {'name': 'check_environment', 'arguments': {}},
        })
        assert r_env['result']['isError'] is False
        env_data = json.loads(r_env['result']['content'][0]['text'])
        assert env_data['packages']['numpy'] is not None
        assert 'cuda_available' in env_data['cuda']

        html = tmp_path / 'anim.html'
        html.write_text("""<!doctype html>
<html><body style="margin:0;background:#111">
<div id="pill" style="position:absolute;left:20px;top:40px;width:60px;height:30px;background:#38bdf8"></div>
<script>
  const el = document.getElementById('pill');
  function tick() {
    const p = Math.min(1, Math.max(0, performance.now() / 300));
    el.style.transform = `translate3d(${150 * p}px, 0px, 0px)`;
    requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);
</script>
</body></html>
""", encoding='utf-8')

        r_gsap = _rpc(proc, {
            'jsonrpc': '2.0', 'id': 5, 'method': 'tools/call',
            'params': {
                'name': 'export_gsap',
                'arguments': {
                    'url': html.as_uri(),
                    'fps': 60,
                    'frame_count': 20,
                    'width': 320,
                    'height': 160,
                    'verify': True,
                    'px_tol': 0.5,
                },
            },
        })
        assert r_gsap['result']['isError'] is False, r_gsap['result']['content'][0]['text']
        gsap_data = json.loads(r_gsap['result']['content'][0]['text'])
        assert 'gsap.timeline()' in gsap_data['gsap']
        assert '@keyframes' in gsap_data['css']
        assert gsap_data['tweens'] >= 1
        assert gsap_data['score']['rect_err_max_px'] < 0.5
    finally:
        proc.stdin.close()
        proc.wait(timeout=5)


def test_mcp_async_jobs_status_and_cancel(tmp_path):
    """Verify track_clip returns job_id immediately, logs to cache dir, and supports job_status & job_cancel."""
    cache_dir = tmp_path / 'shot_cache'
    cfg_path = tmp_path / 'dummy_shot.json'
    cfg_path.write_text(json.dumps({
        'frames': [0, 1],
        'footage': {'pattern': str(tmp_path / 'missing_{f:03d}.png')},
        'work_size': [64, 64],
        'cache': str(cache_dir),
        'out': {'motion': str(tmp_path / 'motion.json')},
    }), encoding='utf-8')

    proc = _spawn_server()
    try:
        # 1. track_clip starts asynchronously and returns job_id immediately
        r_start = _rpc(proc, {
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
            'params': {'name': 'track_clip', 'arguments': {'config': str(cfg_path), 'stage': 'masks'}},
        })
        assert r_start['result']['isError'] is False, r_start['result']['content'][0]['text']
        job = json.loads(r_start['result']['content'][0]['text'])
        assert job['job_id'].startswith('track_clip_')
        assert job['state'] == 'running'
        assert os.path.dirname(job['log_path']) == os.path.realpath(str(cache_dir))

        # 2. Poll job_status against a generous deadline until the short dummy job finishes
        st = None
        deadline = time.monotonic() + 60.0
        while time.monotonic() < deadline:
            r_st = _rpc(proc, {
                'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                'params': {'name': 'job_status', 'arguments': {'job_id': job['job_id']}},
            })
            assert r_st['result']['isError'] is False
            st = json.loads(r_st['result']['content'][0]['text'])
            if st['state'] != 'running':
                break
            time.sleep(0.1)
        assert st is not None and st['state'] in ('done', 'error'), f'Job did not finish before deadline: {st}'
        assert os.path.isfile(st['log_path'])
        assert isinstance(st['log_tail'], list)

        # 3. Start an async record_website job and cancel it cleanly via job_cancel
        html = tmp_path / 'page.html'
        html.write_text('<!doctype html><html><body>hi</body></html>', encoding='utf-8')
        rec_out = tmp_path / 'async_rec'
        r_rec = _rpc(proc, {
            'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call',
            'params': {
                'name': 'record_website',
                'arguments': {'url': html.as_uri(), 'out_dir': str(rec_out), 'frame_count': 200, 'async_job': True},
            },
        })
        assert r_rec['result']['isError'] is False
        rec_job = json.loads(r_rec['result']['content'][0]['text'])
        assert rec_job['state'] == 'running'

        r_can = _rpc(proc, {
            'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call',
            'params': {'name': 'job_cancel', 'arguments': {'job_id': rec_job['job_id']}},
        })
        assert r_can['result']['isError'] is False
        can_data = json.loads(r_can['result']['content'][0]['text'])
        assert can_data['state'] == 'canceled'
    finally:
        proc.stdin.close()
        proc.wait(timeout=5)


def test_mcp_write_guards_workspace_and_url_allowlist(tmp_path):
    """Verify non-empty out_dir refusal, MOTIONK_WORKSPACE confinement, and URL scheme allowlist."""
    ws = tmp_path / 'workspace'
    ws.mkdir()
    outside = tmp_path / 'outside'
    outside.mkdir()

    existing = ws / 'occupied'
    existing.mkdir()
    (existing / 'keep.txt').write_text('do not clobber', encoding='utf-8')

    html = ws / 'ok.html'
    html.write_text('<!doctype html><html><body>ok</body></html>', encoding='utf-8')

    proc = _spawn_server(env_extra={'MOTIONK_WORKSPACE': str(ws)})
    try:
        # 1. URL scheme allowlist: javascript: and chrome: rejected
        for bad_url in ('javascript:alert(1)', 'chrome://settings', 'data:text/html,hi'):
            r = _rpc(proc, {
                'jsonrpc': '2.0', 'id': 10, 'method': 'tools/call',
                'params': {'name': 'record_website', 'arguments': {'url': bad_url, 'out_dir': str(ws / 'b1')}},
            })
            assert r['result']['isError'] is True
            assert 'Disallowed URL scheme' in r['result']['content'][0]['text']

        # 2. Non-empty existing out_dir refused unless overwrite=True
        r_clob = _rpc(proc, {
            'jsonrpc': '2.0', 'id': 11, 'method': 'tools/call',
            'params': {'name': 'record_website', 'arguments': {'url': html.as_uri(), 'out_dir': str(existing), 'frame_count': 2}},
        })
        assert r_clob['result']['isError'] is True
        assert 'overwrite' in r_clob['result']['content'][0]['text'].lower()

        # 3. MOTIONK_WORKSPACE escape refused
        r_esc = _rpc(proc, {
            'jsonrpc': '2.0', 'id': 12, 'method': 'tools/call',
            'params': {'name': 'record_website', 'arguments': {'url': html.as_uri(), 'out_dir': str(outside / 'escape'), 'frame_count': 2}},
        })
        assert r_esc['result']['isError'] is True
        assert 'MOTIONK_WORKSPACE' in r_esc['result']['content'][0]['text']
    finally:
        proc.stdin.close()
        proc.wait(timeout=5)


def test_mcp_spec_v2_tools(tmp_path):
    """Verify P20 spec-native MCP tools: describe_motion, compare_motion, export_spec, import_spec."""
    src_3d = os.path.join(ROOT, 'tests', 'assets', 'spec', 'object_and_camera_3d.motionk.json')
    src_web = os.path.join(ROOT, 'tests', 'assets', 'spec', 'web_reveal_stagger.motionk.json')
    usda_out = tmp_path / 'scene.usda'
    reimp_out = tmp_path / 'reimp.motionk.json'

    proc = _spawn_server()
    try:
        r_desc = _rpc(proc, {
            'jsonrpc': '2.0', 'id': 20, 'method': 'tools/call',
            'params': {'name': 'describe_motion', 'arguments': {'spec_path': src_web}},
        })
        assert r_desc['result']['isError'] is False, r_desc['result']['content'][0]['text']
        desc = json.loads(r_desc['result']['content'][0]['text'])
        assert 'summary' in desc and 'tokens' in desc and 'patterns' in desc

        r_cmp = _rpc(proc, {
            'jsonrpc': '2.0', 'id': 21, 'method': 'tools/call',
            'params': {'name': 'compare_motion', 'arguments': {'spec_a': src_3d, 'spec_b': src_3d}},
        })
        assert r_cmp['result']['isError'] is False, r_cmp['result']['content'][0]['text']
        cmp_data = json.loads(r_cmp['result']['content'][0]['text'])
        assert cmp_data['shared_channels'] >= 1

        r_exp = _rpc(proc, {
            'jsonrpc': '2.0', 'id': 22, 'method': 'tools/call',
            'params': {'name': 'export_spec', 'arguments': {'spec_path': src_3d, 'out_path': str(usda_out)}},
        })
        assert r_exp['result']['isError'] is False, r_exp['result']['content'][0]['text']
        assert usda_out.is_file() and usda_out.stat().st_size > 0

        r_imp = _rpc(proc, {
            'jsonrpc': '2.0', 'id': 23, 'method': 'tools/call',
            'params': {'name': 'import_spec', 'arguments': {'src_path': str(usda_out), 'out_path': str(reimp_out)}},
        })
        assert r_imp['result']['isError'] is False, r_imp['result']['content'][0]['text']
        imp_data = json.loads(r_imp['result']['content'][0]['text'])
        assert imp_data['validation_errors'] == []
    finally:
        proc.stdin.close()
        proc.wait(timeout=5)
