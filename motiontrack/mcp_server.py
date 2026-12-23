"""MotionK Model Context Protocol (MCP) stdio server (P9).

Zero-dependency JSON-RPC 2.0 MCP server over newline-delimited stdio, allowing
Claude Code, Antigravity, Codex, Cursor, or any MCP client to call MotionK tools:

    python -m motiontrack.mcp_server

Exposed tools:
  - open_session, track_camera, wait, tell, look, export_camera: footage in MotionK Studio, where a
    person steers what the agent does (motiontrack/studio)
  - check_environment: inspect Python deps, CUDA GPU/VRAM, Playwright, and third_party trackers
  - track_clip:        launch track3d.py as a background job (returns job_id immediately)
  - job_status:        query state, last ~40 log lines, and outputs of a background job
  - job_cancel:        terminate a running background job
  - record_website:    capture a URL on a frozen stepped clock (Capture Bundle v1, P6)
  - analyse_website:   analyse a Capture Bundle v1 into CSS/GSAP + per-element re-render score (P7)
  - export_gsap:       return generated GSAP + CSS code and scores from a bundle or URL

Safety:
  - All subprocesses use fixed argument lists (never shell=True).
  - Non-empty existing out_dir directories are refused unless overwrite=True.
  - When MOTIONK_WORKSPACE is set, every resolved path must stay inside it.
  - URLs are strictly allowlisted to http://, https://, and file:// schemes.
"""
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from urllib.parse import urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from motiontrack.eyes import tools as eyes  # noqa: E402
from motiontrack.studio import tools as studio  # noqa: E402  (needs ROOT on the path)

PROTOCOL_VERSION = '2024-11-05'
SERVER_INFO = {'name': 'motionk', 'version': '0.2.0'}
ALLOWED_STAGES = ('all', 'masks', 'tracks', 'solve', 'review')
ALLOWED_URL_SCHEMES = ('http', 'https', 'file')
DEFAULT_ASYNC_FRAME_THRESHOLD = 120

# In-memory registry of active/recent jobs (persisted metadata also lives in cache/mcp_jobs/)
_JOBS = {}  # job_id -> {'proc': Popen|None, 'meta': dict, 'meta_path': str, 'log_fh': file|None}


def _jobs_index_dir():
    d = os.path.join(ROOT, 'cache', 'mcp_jobs')
    os.makedirs(d, exist_ok=True)
    return d


def _resolve_path(path_str):
    """Resolve path and enforce MOTIONK_WORKSPACE boundary if configured."""
    resolved = os.path.realpath(os.path.abspath(str(path_str)))
    ws = (os.environ.get('MOTIONK_WORKSPACE') or '').strip()
    if ws:
        ws_real = os.path.realpath(os.path.abspath(ws))
        try:
            common = os.path.commonpath([ws_real, resolved])
        except ValueError:
            common = ''
        if common != ws_real:
            raise PermissionError(f'Path {resolved!r} escapes MOTIONK_WORKSPACE ({ws_real!r})')
    return resolved


def _check_out_dir(out_dir, overwrite=False):
    """Resolve out_dir and refuse clobbering a non-empty existing directory unless overwrite=True."""
    resolved = _resolve_path(out_dir)
    if os.path.exists(resolved):
        if not os.path.isdir(resolved):
            raise FileExistsError(f'out_dir exists and is not a directory: {resolved}')
        if not overwrite and any(os.scandir(resolved)):
            raise FileExistsError(
                f'Refusing to overwrite non-empty directory {resolved!r}; pass overwrite=true to allow.'
            )
    return resolved


def _validate_url(url):
    """Enforce http / https / file URL scheme allowlist."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError('URL must be a non-empty string')
    parsed = urlparse(url.strip())
    scheme = (parsed.scheme or '').lower()
    if scheme not in ALLOWED_URL_SCHEMES:
        raise ValueError(f'Disallowed URL scheme {scheme!r}; allowed schemes: {", ".join(ALLOWED_URL_SCHEMES)}')
    return url.strip()


def _tail_lines(path, n=40):
    if not path or not os.path.isfile(path):
        return []
    try:
        lines = Path(path).read_text(encoding='utf-8', errors='replace').splitlines()
        return lines[-n:]
    except OSError:
        return []


def _save_job_meta(meta, meta_path):
    os.makedirs(os.path.dirname(meta_path), exist_ok=True)
    Path(meta_path).write_text(json.dumps(meta, indent=2), encoding='utf-8')


def _start_job(kind, cmd, log_dir, extra_meta=None):
    """Launch a background subprocess job with a persistent log file and metadata JSON."""
    os.makedirs(log_dir, exist_ok=True)
    job_id = f'{kind}_{uuid.uuid4().hex[:10]}'
    log_path = os.path.join(log_dir, f'mcp_job_{job_id}.log')
    meta_path = os.path.join(_jobs_index_dir(), f'{job_id}.json')

    log_fh = open(log_path, 'w', encoding='utf-8')
    proc = subprocess.Popen(
        cmd,
        cwd=ROOT,
        stdout=log_fh,
        stderr=subprocess.STDOUT,
        text=True,
    )
    meta = {
        'job_id': job_id,
        'kind': kind,
        'pid': proc.pid,
        'state': 'running',
        'returncode': None,
        'log_path': log_path,
        **(extra_meta or {}),
    }
    _save_job_meta(meta, meta_path)
    _JOBS[job_id] = {'proc': proc, 'meta': meta, 'meta_path': meta_path, 'log_fh': log_fh}
    return dict(meta)


def _refresh_job(job_id):
    entry = _JOBS.get(job_id)
    if entry is not None:
        proc = entry['proc']
        meta = entry['meta']
        if proc is not None and meta['state'] == 'running':
            rc = proc.poll()
            if rc is not None:
                meta['returncode'] = rc
                meta['state'] = 'done' if rc == 0 else 'error'
                if entry['log_fh'] is not None:
                    try:
                        entry['log_fh'].close()
                    except Exception:
                        pass
                    entry['log_fh'] = None
                _save_job_meta(meta, entry['meta_path'])
        out = dict(meta)
        out['log_tail'] = _tail_lines(meta.get('log_path'), 40)
        if 'motion_path' in out:
            out['motion_exists'] = bool(out['motion_path'] and os.path.isfile(out['motion_path']))
        return out

    # Fallback: read persisted job metadata from disk (survives server restart)
    meta_path = os.path.join(_jobs_index_dir(), f'{job_id}.json')
    if not os.path.isfile(meta_path):
        raise KeyError(f'Unknown job_id: {job_id!r}')
    meta = json.loads(Path(meta_path).read_text(encoding='utf-8'))
    if meta.get('state') == 'running':
        # Check if PID is still alive
        pid = meta.get('pid')
        alive = False
        if pid:
            try:
                os.kill(int(pid), 0)
                alive = True
            except OSError:
                alive = False
        if not alive:
            meta['state'] = 'unknown_exited'
    out = dict(meta)
    out['log_tail'] = _tail_lines(meta.get('log_path'), 40)
    if 'motion_path' in out:
        out['motion_exists'] = bool(out['motion_path'] and os.path.isfile(out['motion_path']))
    return out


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
        'description': (
            'Start the MotionK 3D rigid object tracker (track3d.py) as an async background job '
            'and return job_id immediately. Poll with job_status(job_id) or stop with job_cancel(job_id).'
        ),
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
        'name': 'job_status',
        'description': 'Check the state, last ~40 log lines, and output paths of a background MotionK job.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'job_id': {'type': 'string', 'description': 'Job ID returned by track_clip/record_website/analyse_website.'},
            },
            'required': ['job_id'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'job_cancel',
        'description': 'Terminate a running background MotionK job.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'job_id': {'type': 'string', 'description': 'Job ID to cancel.'},
            },
            'required': ['job_id'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'record_website',
        'description': (
            'Record a URL (http/https/file) on a frozen, stepped CDP clock into a Capture Bundle v1 directory (P6). '
            'Runs as a background job automatically when frame_count > 120 or async_job=true.'
        ),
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
                'overwrite': {'type': 'boolean', 'default': False, 'description': 'Allow writing into a non-empty out_dir.'},
                'async_job': {'type': 'boolean', 'default': False, 'description': 'Run asynchronously and return job_id.'},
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
                'overwrite': {'type': 'boolean', 'default': False, 'description': 'Allow writing into a non-empty out_dir.'},
                'async_job': {'type': 'boolean', 'default': False, 'description': 'Run asynchronously and return job_id.'},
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
                'url': {'type': 'string', 'description': 'Optional URL (http/https/file) to record and analyse in one call.'},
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
    {
        'name': 'describe_motion',
        'description': 'Describe a MotionK spec v1 document: motion tokens, named patterns, quality checks, and summary (P17/P20).',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'spec_path': {'type': 'string', 'description': 'Path to a .motionk.json document.'},
            },
            'required': ['spec_path'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'compare_motion',
        'description': 'Compare two MotionK spec v1 documents across entities, tokens, and shared channels (P17/P20).',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'spec_a': {'type': 'string', 'description': 'Path to first .motionk.json document.'},
                'spec_b': {'type': 'string', 'description': 'Path to second .motionk.json document.'},
            },
            'required': ['spec_a', 'spec_b'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'export_spec',
        'description': 'Export a MotionK spec v1 document to glTF 2.0, USD ASCII (.usda), Lottie JSON, GSAP, or CSS (P14/P20).',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'spec_path': {'type': 'string', 'description': 'Path to input .motionk.json document.'},
                'out_path': {'type': 'string', 'description': 'Output file path.'},
                'format': {'type': 'string', 'enum': ['gltf', 'usd', 'lottie', 'gsap', 'css']},
            },
            'required': ['spec_path', 'out_path'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'import_spec',
        'description': 'Import glTF 2.0, USD (.usda; .usdc and .usdz when usd-core is installed), or Lottie JSON into a validated MotionK spec v1 document (P15/P20).',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'src_path': {'type': 'string', 'description': 'Path to input .gltf, .usda/.usdc/.usdz, or Lottie .json file.'},
                'out_path': {'type': 'string', 'description': 'Path to output .motionk.json file.'},
                'format': {'type': 'string', 'enum': ['gltf', 'usd', 'lottie']},
            },
            'required': ['src_path', 'out_path'],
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
    cfg_path = _resolve_path(args['config'])
    if not os.path.isfile(cfg_path):
        raise FileNotFoundError(f'Config file not found: {cfg_path}')
    stage = args.get('stage', 'all')
    if stage not in ALLOWED_STAGES:
        raise ValueError(f'Invalid stage {stage!r}; expected one of {ALLOWED_STAGES}')

    cfg = json.loads(Path(cfg_path).read_text(encoding='utf-8'))
    base = os.path.dirname(cfg_path)
    P = lambda p: p if os.path.isabs(p) else os.path.normpath(os.path.join(base, p))
    cache_dir = _resolve_path(P(cfg.get('cache', 'cache')))
    motion_path = None
    if 'out' in cfg and 'motion' in cfg['out']:
        motion_path = _resolve_path(P(cfg['out']['motion']))

    cmd = [sys.executable, os.path.join(ROOT, 'track3d.py'), cfg_path, '--stage', stage]
    if args.get('no_tracks'):
        cmd.append('--no-tracks')

    return _start_job(
        'track_clip',
        cmd,
        log_dir=cache_dir,
        extra_meta={'config': cfg_path, 'stage': stage, 'motion_path': motion_path},
    )


def _tool_job_status(args):
    return _refresh_job(args['job_id'])


def _tool_job_cancel(args):
    job_id = args['job_id']
    entry = _JOBS.get(job_id)
    if entry is None:
        raise KeyError(f'Active job not found in this server process: {job_id!r}')
    proc = entry['proc']
    meta = entry['meta']
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)
    meta['state'] = 'canceled'
    meta['returncode'] = proc.returncode if proc is not None else meta.get('returncode')
    if entry['log_fh'] is not None:
        try:
            entry['log_fh'].close()
        except Exception:
            pass
        entry['log_fh'] = None
    _save_job_meta(meta, entry['meta_path'])
    out = dict(meta)
    out['log_tail'] = _tail_lines(meta.get('log_path'), 40)
    return out


def _tool_record_website(args):
    url = _validate_url(args['url'])
    out_dir = _check_out_dir(args['out_dir'], overwrite=bool(args.get('overwrite', False)))
    frame_count = int(args.get('frame_count', 60))
    use_async = bool(args.get('async_job', False)) or frame_count > DEFAULT_ASYNC_FRAME_THRESHOLD

    if use_async:
        os.makedirs(out_dir, exist_ok=True)
        cmd = [
            sys.executable, '-m', 'motiontrack.web.recorder', 'record',
            url, out_dir,
            '--fps', str(args.get('fps', 60)),
            '--frames', str(frame_count),
            '--width', str(args.get('width', 1440)),
            '--height', str(args.get('height', 900)),
            '--dpr', str(args.get('dpr', 1.0)),
            '--seed', str(args.get('random_seed', 1)),
        ]
        if args.get('inputs'):
            in_path = os.path.join(out_dir, '_mcp_inputs.jsonl')
            with open(in_path, 'w', encoding='utf-8') as fh:
                for ev in args['inputs']:
                    fh.write(json.dumps(ev) + '\n')
            cmd.extend(['--inputs', in_path])
        return _start_job('record_website', cmd, log_dir=out_dir, extra_meta={'out_dir': out_dir, 'url': url})

    from motiontrack.web.recorder import record_page

    out = record_page(
        url,
        out_dir,
        fps=args.get('fps', 60),
        frame_count=frame_count,
        viewport=(args.get('width', 1440), args.get('height', 900)),
        device_pixel_ratio=args.get('dpr', 1.0),
        inputs=args.get('inputs'),
        random_seed=args.get('random_seed', 1),
    )
    manifest = json.loads(Path(os.path.join(out, 'manifest.json')).read_text(encoding='utf-8'))
    return {'bundle_dir': out, 'manifest': manifest}


def _tool_analyse_website(args):
    bundle_dir = _resolve_path(args['bundle_dir'])
    if not os.path.isdir(bundle_dir):
        raise FileNotFoundError(f'Bundle directory not found: {bundle_dir}')
    out_dir = _check_out_dir(
        args.get('out_dir') or os.path.join(bundle_dir, 'analysis'),
        overwrite=bool(args.get('overwrite', False)),
    )
    manifest_path = os.path.join(bundle_dir, 'manifest.json')
    frame_count = 0
    if os.path.isfile(manifest_path):
        frame_count = int(json.loads(Path(manifest_path).read_text(encoding='utf-8'))['clock']['frame_count'])
    use_async = bool(args.get('async_job', False)) or frame_count > DEFAULT_ASYNC_FRAME_THRESHOLD

    if use_async:
        os.makedirs(out_dir, exist_ok=True)
        cmd = [
            sys.executable, '-m', 'motiontrack.web.analyser',
            bundle_dir, out_dir,
            '--px-tol', str(args.get('px_tol', 0.5)),
        ]
        if not args.get('verify', True):
            cmd.append('--no-verify')
        return _start_job('analyse_website', cmd, log_dir=out_dir, extra_meta={'bundle_dir': bundle_dir, 'out_dir': out_dir})

    from motiontrack.web.analyser import analyse_bundle

    return analyse_bundle(
        bundle_dir,
        out_dir,
        verify=bool(args.get('verify', True)),
        px_tol=float(args.get('px_tol', 0.5)),
    )


def _tool_export_gsap(args):
    from motiontrack.web.analyser import analyse_bundle
    from motiontrack.web.recorder import record_page

    bundle_dir = args.get('bundle_dir')
    tmp_ctx = None
    try:
        if bundle_dir:
            bundle_dir = _resolve_path(bundle_dir)
        else:
            url = _validate_url(args.get('url'))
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


def _tool_describe_motion(args):
    from motiontrack import spec
    from motiontrack.spec.analysis import describe_motion

    path = _resolve_path(args['spec_path'])
    doc = spec.load(path)
    return describe_motion(doc)


def _tool_compare_motion(args):
    from motiontrack import spec
    from motiontrack.spec.analysis import compare_specs

    doc_a = spec.load(_resolve_path(args['spec_a']))
    doc_b = spec.load(_resolve_path(args['spec_b']))
    return compare_specs(doc_a, doc_b)


def _tool_export_spec(args):
    from motiontrack import spec
    from motiontrack.spec.__main__ import _infer_format

    src = _resolve_path(args['spec_path'])
    dst = _resolve_path(args['out_path'])
    fmt = args.get('format') or _infer_format(dst)
    if fmt not in ('gltf', 'usd', 'lottie', 'gsap', 'css'):
        raise ValueError(f'Could not infer export format from {dst!r}; pass format')
    doc = spec.load(src)
    if fmt == 'gltf':
        from motiontrack.export.gltf import export_gltf
        export_gltf(doc, dst)
    elif fmt == 'usd':
        from motiontrack.export.usd import export_usd
        export_usd(doc, dst)
    elif fmt == 'lottie':
        from motiontrack.export.lottie import export_lottie
        export_lottie(doc, dst)
    else:
        from motiontrack.spec.web import to_program
        from motiontrack.web.codegen import emit_css, emit_gsap
        prog = to_program(doc)
        code = emit_gsap(prog) if fmt == 'gsap' else emit_css(prog)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        Path(dst).write_text(code, encoding='utf-8')
    return {'out_path': dst, 'format': fmt, 'bytes': os.path.getsize(dst)}


def _tool_import_spec(args):
    from motiontrack import spec
    from motiontrack.spec.__main__ import _infer_format
    from motiontrack.spec.importers import from_gltf, from_lottie, from_usda

    src = _resolve_path(args['src_path'])
    dst = _resolve_path(args['out_path'])
    fmt = args.get('format') or _infer_format(src, reading=True)
    if fmt not in ('gltf', 'usd', 'lottie'):
        raise ValueError(f'Could not infer import format from {src!r}; pass format')
    if fmt == 'gltf':
        doc = from_gltf(src)
    elif fmt == 'usd':
        doc = from_usda(src)
    else:
        doc = from_lottie(src)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    spec.save(doc, dst)
    errs = spec.validate(doc)
    return {
        'out_path': dst,
        'format': fmt,
        'entities': len(doc['entities']),
        'channels': len(doc['channels']),
        'validation_errors': errs,
    }


_HANDLERS = {
    'check_environment': _tool_check_environment,
    'track_clip': _tool_track_clip,
    'job_status': _tool_job_status,
    'job_cancel': _tool_job_cancel,
    'record_website': _tool_record_website,
    'analyse_website': _tool_analyse_website,
    'export_gsap': _tool_export_gsap,
    'describe_motion': _tool_describe_motion,
    'compare_motion': _tool_compare_motion,
    'export_spec': _tool_export_spec,
    'import_spec': _tool_import_spec,
}

TOOLS[:0] = eyes.TOOLS + studio.TOOLS             # first in the list: this is where an agent should start
_HANDLERS.update({k: (lambda a, f=f: f(a, _resolve_path)) for k, f in {**studio.HANDLERS, **eyes.HANDLERS}.items()})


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
                'instructions': eyes.GUIDE + 'For camera tracking and rebuilding websites: ' + studio.GUIDE,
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
            if isinstance(payload, dict) and '_text' in payload:
                return {'jsonrpc': '2.0', 'id': req_id, 'result': {'content': eyes.content(payload), 'isError': False}}
            jpeg = payload.pop('_jpeg', None) if isinstance(payload, dict) else None
            image = [{'type': 'image', 'data': jpeg, 'mimeType': 'image/jpeg'}] if jpeg else []
            return {
                'jsonrpc': '2.0',
                'id': req_id,
                'result': {
                    'content': [{'type': 'text', 'text': json.dumps(payload, separators=(',', ':'))}] + image,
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
