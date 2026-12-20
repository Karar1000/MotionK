"""End-to-end stdio JSON-RPC 2.0 MCP server tests for MotionK (P9)."""
import json
import os
import subprocess
import sys

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))


def _rpc(proc, req):
    proc.stdin.write(json.dumps(req) + '\n')
    proc.stdin.flush()
    if 'id' not in req:
        return None
    line = proc.stdout.readline()
    assert line, f'MCP server closed stdout unexpectedly (stderr={proc.stderr.read()})'
    return json.loads(line)


def test_mcp_stdio_protocol_and_export_gsap(tmp_path):
    """Spawn `python -m motiontrack.mcp_server` and verify initialize, tools/list, check_environment, and export_gsap."""
    proc = subprocess.Popen(
        [sys.executable, '-m', 'motiontrack.mcp_server'],
        cwd=ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        # 1. initialize + initialized notification + ping
        r_init = _rpc(proc, {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})
        assert r_init['result']['serverInfo']['name'] == 'motionk'
        assert 'tools' in r_init['result']['capabilities']
        _rpc(proc, {'jsonrpc': '2.0', 'method': 'notifications/initialized'})
        r_ping = _rpc(proc, {'jsonrpc': '2.0', 'id': 2, 'method': 'ping'})
        assert r_ping['result'] == {}

        # 2. tools/list
        r_list = _rpc(proc, {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/list'})
        names = {t['name'] for t in r_list['result']['tools']}
        assert {'check_environment', 'track_clip', 'record_website', 'analyse_website', 'export_gsap'} <= names

        # 3. tools/call: check_environment
        r_env = _rpc(proc, {
            'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call',
            'params': {'name': 'check_environment', 'arguments': {}},
        })
        assert r_env['result']['isError'] is False
        env_data = json.loads(r_env['result']['content'][0]['text'])
        assert env_data['packages']['numpy'] is not None
        assert 'cuda_available' in env_data['cuda']

        # 4. tools/call: export_gsap end-to-end on a synthetic animated page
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

        # 5. Error handling: bad stage in track_clip returns structured isError=True
        r_err = _rpc(proc, {
            'jsonrpc': '2.0', 'id': 6, 'method': 'tools/call',
            'params': {'name': 'track_clip', 'arguments': {'config': '/nonexistent.json', 'stage': 'all'}},
        })
        assert r_err['result']['isError'] is True
    finally:
        proc.stdin.close()
        proc.wait(timeout=5)
