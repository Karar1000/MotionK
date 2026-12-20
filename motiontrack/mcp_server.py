"""MotionK Model Context Protocol (MCP) stdio server (P9).

Zero-dependency JSON-RPC 2.0 MCP server over newline-delimited stdio, allowing
Claude Code, Antigravity, Codex, Cursor, or any MCP client to call MotionK tools:

    python -m motiontrack.mcp_server

Exposed tools:
  - check_environment: inspect Python deps, CUDA GPU/VRAM, Playwright, and third_party trackers
  - track_clip:        run track3d.py on a 3D shot config with allowlisted --stage
  - record_website:    capture a URL on a frozen stepped clock (Capture Bundle v1, P6)
  - analyse_website:   analyse a Capture Bundle v1 into CSS/GSAP + per-element re-render score (P7)
  - export_gsap:       return generated GSAP + CSS code and scores from a bundle or URL
"""
import contextlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

PROTOCOL_VERSION = '2024-11-05'
SERVER_INFO = {'name': 'motionk', 'version': '0.1.0'}
ALLOWED_STAGES = ('all', 'masks', 'tracks', 'solve', 'review')

TOOLS = [
    {
        'name': 'check_environment',
        'description': 'Check Python dependencies, CUDA GPU/VRAM, Playwright, and third_party tracker assets.',
        'inputSchema': {
            'type': 'object',
            'properties': {},
            'additionalProperties': False,
        },
    },
    {
        'name': 'track_clip',
        'description': 'Run the MotionK 3D rigid object tracker (track3d.py) on a shot config JSON.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'config': {'type': 'string', 'description': 'Path to the shot config JSON file.'},
                'stage': {
                    'type': 'string',
                    'enum': list(ALLOWED_STAGES),
                    'default': 'all',
                    'description': 'Pipeline stage to run.',
                },
                'no_tracks': {
                    'type': 'boolean',
                    'default': False,
                    'description': 'Debug flag: solve with silhouettes/edges only (no point tracks).',
                },
            },
            'required': ['config'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'record_website',
        'description': 'Record a URL on a frozen, stepped CDP clock into a Capture Bundle v1 directory (P6).',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'url': {'type': 'string', 'description': 'Page URL (http://, https://, or file://).'},
                'out_dir': {'type': 'string', 'description': 'Directory where the Capture Bundle v1 will be written.'},
                'fps': {'type': 'number', 'default': 60},
                'frame_count': {'type': 'integer', 'default': 60},
                'width': {'type': 'integer', 'default': 1440},
                'height': {'type': 'integer', 'default': 900},
                'dpr': {'type': 'number', 'default': 1.0},
                'inputs': {'type': 'array', 'items': {'type': 'object'}, 'description': 'Optional input events.'},
                'random_seed': {'type': 'integer', 'default': 1},
            },
            'required': ['url', 'out_dir'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'analyse_website',
        'description': 'Analyse a Capture Bundle v1 into fitted curves, CSS/GSAP code, and per-element re-render scores (P7).',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'bundle_dir': {'type': 'string', 'description': 'Path to a Capture Bundle v1 directory.'},
                'out_dir': {'type': 'string', 'description': 'Optional output directory (default: <bundle_dir>/analysis).'},
                'verify': {'type': 'boolean', 'default': True, 'description': 'Run P6 re-render verification loop.'},
                'px_tol': {'type': 'number', 'default': 0.5, 'description': 'Target max element rect error in px.'},
            },
            'required': ['bundle_dir'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'export_gsap',
        'description': 'Export GSAP and CSS animation code (plus per-element scores) from a Capture Bundle v1 or URL.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'bundle_dir': {'type': 'string', 'description': 'Existing Capture Bundle v1 directory.'},
                'url': {'type': 'string', 'description': 'Optional URL to record and analyse in one call (if bundle_dir omitted).'},
                'fps': {'type': 'number', 'default': 60},
                'frame_count': {'type': 'integer', 'default': 60},
                'width': {'type': 'integer', 'default': 1280},
                'height': {'type': 'integer', 'default': 720},
                'verify': {'type': 'boolean', 'default': True},
                'px_tol': {'type': 'number', 'default': 0.5},
            },
            'additionalProperties': False,
        },
    },
]


def _tool_check_environment(_args):
    pkgs = {}
    for mod in ('numpy', 'scipy', 'cv2', 'trimesh', 'embreex', 'playwright'):
        try:
            m = __import__(mod)
            pkgs[mod] = getattr(m, '__version__', 'installed')
        except ImportError:
            pkgs[mod] = None

    cuda = {'torch': None, 'cuda_available': False, 'gpus': []}
    try:
        import torch
        cuda['torch'] = torch.__version__
        cuda['cuda_available'] = bool(torch.cuda.is_available())
        if cuda['cuda_available']:
            for i in range(torch.cuda.device_count()):
                p = torch.cuda.get_device_properties(i)
                cuda['gpus'].append({'name': p.name, 'vram_gb': round(p.total_memory / (1024 ** 3), 2)})
    except ImportError:
        pass

    tp = os.path.join(ROOT, 'third_party')
    assets = {
        'cowtracker_repo': os.path.isdir(os.path.join(tp, 'cowtracker-main')),
        'alltracker_repo': os.path.isdir(os.path.join(tp, 'alltracker-master')),
        'cowtracker_weights': os.path.isfile(os.path.join(tp, 'weights', 'cowtracker_model.pth')),
        'alltracker_weights': os.path.isfile(os.path.join(tp, 'weights', 'alltracker.pth')),
    }
    return {
        'python': sys.version.split()[0],
        'packages': pkgs,
        'cuda': cuda,
        'third_party': assets,
    }


def _tool_track_clip(args):
    cfg_path = os.path.abspath(args['config'])
    if not os.path.isfile(cfg_path):
        raise FileNotFoundError(f'Config file not found: {cfg_path}')
    stage = args.get('stage', 'all')
    if stage not in ALLOWED_STAGES:
        raise ValueError(f'Invalid stage {stage!r}; expected one of {ALLOWED_STAGES}')

    cmd = [sys.executable, os.path.join(ROOT, 'track3d.py'), cfg_path, '--stage', stage]
    if args.get('no_tracks'):
        cmd.append('--no-tracks')

    res = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    cfg = json.loads(Path(cfg_path).read_text(encoding='utf-8'))
    motion_path = None
    if 'out' in cfg and 'motion' in cfg['out']:
        mp = cfg['out']['motion']
        motion_path = mp if os.path.isabs(mp) else os.path.normpath(os.path.join(os.path.dirname(cfg_path), mp))

    return {
        'returncode': res.returncode,
        'config': cfg_path,
        'stage': stage,
        'motion_path': motion_path,
        'motion_exists': bool(motion_path and os.path.isfile(motion_path)),
        'stdout_tail': res.stdout[-2000:],
        'stderr_tail': res.stderr[-2000:],
    }


def _tool_record_website(args):
    from motiontrack.web.recorder import record_page

    out = record_page(
        args['url'],
        args['out_dir'],
        fps=args.get('fps', 60),
        frame_count=args.get('frame_count', 60),
        viewport=(args.get('width', 1440), args.get('height', 900)),
        device_pixel_ratio=args.get('dpr', 1.0),
        inputs=args.get('inputs'),
        random_seed=args.get('random_seed', 1),
    )
    manifest = json.loads(Path(os.path.join(out, 'manifest.json')).read_text(encoding='utf-8'))
    return {'bundle_dir': out, 'manifest': manifest}


def _tool_analyse_website(args):
    from motiontrack.web.analyser import analyse_bundle

    res = analyse_bundle(
        args['bundle_dir'],
        args.get('out_dir'),
        verify=bool(args.get('verify', True)),
        px_tol=float(args.get('px_tol', 0.5)),
    )
    return res


def _tool_export_gsap(args):
    from motiontrack.web.analyser import analyse_bundle
    from motiontrack.web.recorder import record_page

    bundle_dir = args.get('bundle_dir')
    tmp_ctx = None
    try:
        if not bundle_dir:
            url = args.get('url')
            if not url:
                raise ValueError('Provide either bundle_dir or url')
            tmp_ctx = tempfile.TemporaryDirectory(prefix='motionk_mcp_')
            bundle_dir = record_page(
                url,
                os.path.join(tmp_ctx.name, 'bundle'),
                fps=args.get('fps', 60),
                frame_count=args.get('frame_count', 60),
                viewport=(args.get('width', 1280), args.get('height', 720)),
            )

        out_dir = os.path.join(bundle_dir, 'analysis')
        res = analyse_bundle(
            bundle_dir,
            out_dir,
            verify=bool(args.get('verify', True)),
            px_tol=float(args.get('px_tol', 0.5)),
        )
        gsap_code = Path(res['files']['gsap']).read_text(encoding='utf-8')
        css_code = Path(res['files']['css']).read_text(encoding='utf-8')
        return {
            'gsap': gsap_code,
            'css': css_code,
            'tweens': len(res['program']['tweens']),
            'staggers': len(res['program']['staggers']),
            'score': res['score'],
        }
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


_HANDLERS = {
    'check_environment': _tool_check_environment,
    'track_clip': _tool_track_clip,
    'record_website': _tool_record_website,
    'analyse_website': _tool_analyse_website,
    'export_gsap': _tool_export_gsap,
}


def handle_request(req):
    """Process one parsed JSON-RPC 2.0 request dict; return response dict or None for notifications."""
    req_id = req.get('id')
    method = req.get('method')
    params = req.get('params') or {}

    if method == 'notifications/initialized' or (req_id is None and str(method).startswith('notifications/')):
        return None

    if method == 'initialize':
        return {
            'jsonrpc': '2.0',
            'id': req_id,
            'result': {
                'protocolVersion': PROTOCOL_VERSION,
                'capabilities': {'tools': {}},
                'serverInfo': SERVER_INFO,
            },
        }

    if method == 'ping':
        return {'jsonrpc': '2.0', 'id': req_id, 'result': {}}

    if method == 'tools/list':
        return {'jsonrpc': '2.0', 'id': req_id, 'result': {'tools': TOOLS}}

    if method == 'tools/call':
        name = params.get('name')
        args = params.get('arguments') or {}
        fn = _HANDLERS.get(name)
        if fn is None:
            return {
                'jsonrpc': '2.0',
                'id': req_id,
                'result': {
                    'content': [{'type': 'text', 'text': f'Unknown tool: {name!r}'}],
                    'isError': True,
                },
            }
        try:
            # Keep stdout strictly reserved for JSON-RPC frames
            with contextlib.redirect_stdout(sys.stderr):
                payload = fn(args)
            return {
                'jsonrpc': '2.0',
                'id': req_id,
                'result': {
                    'content': [{'type': 'text', 'text': json.dumps(payload, indent=2)}],
                    'isError': False,
                },
            }
        except Exception as exc:
            return {
                'jsonrpc': '2.0',
                'id': req_id,
                'result': {
                    'content': [{'type': 'text', 'text': f'{type(exc).__name__}: {exc}'}],
                    'isError': True,
                },
            }

    return {
        'jsonrpc': '2.0',
        'id': req_id,
        'error': {'code': -32601, 'message': f'Method not found: {method!r}'},
    }


def serve_stdio(stdin=None, stdout=None):
    """Run the newline-delimited JSON-RPC 2.0 MCP loop over stdio."""
    inp = stdin or sys.stdin
    out = stdout or sys.stdout
    for raw in inp:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            resp = {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': f'Parse error: {exc}'}}
            out.write(json.dumps(resp) + '\n')
            out.flush()
            continue

        resp = handle_request(req)
        if resp is not None:
            out.write(json.dumps(resp) + '\n')
            out.flush()


if __name__ == '__main__':
    serve_stdio()
