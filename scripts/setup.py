"""One-command first-time setup and environment check for MotionK (P10).

Usage:
    python scripts/setup.py                 # clone trackers, download weights, check GPU/deps
    python scripts/setup.py --check-only    # verify deps, repos, weights, and CUDA without modifying files
    python scripts/setup.py --install-deps  # also run `pip install -r requirements.txt`
    python scripts/setup.py --skip-weights  # clone repos and check environment only
"""
import argparse
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
THIRD_PARTY = os.path.join(ROOT, 'third_party')
WEIGHTS_DIR = os.path.join(THIRD_PARTY, 'weights')

REPOS = {
    'cowtracker': {
        'url': 'https://github.com/facebookresearch/cowtracker.git',
        'dest': os.path.join(THIRD_PARTY, 'cowtracker-main'),
        'submodules': True,
        'required_subdirs': [
            os.path.join('cowtracker', 'thirdparty', 'vggt'),
            os.path.join('cowtracker', 'thirdparty', 'DepthAnythingV2'),
        ],
    },
    'alltracker': {
        'url': 'https://github.com/aharley/alltracker.git',
        'dest': os.path.join(THIRD_PARTY, 'alltracker-master'),
        'submodules': False,
        'required_subdirs': [],
    },
}

WEIGHTS = {
    'alltracker': {
        'dest': os.path.join(WEIGHTS_DIR, 'alltracker.pth'),
        'urls': [
            'https://huggingface.co/aharley/alltracker/resolve/main/alltracker.pth',
        ],
    },
    'cowtracker': {
        'dest': os.path.join(WEIGHTS_DIR, 'cowtracker_model.pth'),
        'urls': [
            'https://huggingface.co/facebook/cowtracker/resolve/main/cowtracker_model.pth',
        ],
    },
}


def _run(cmd, cwd=None):
    print(f'$ {" ".join(cmd)}', flush=True)
    subprocess.run(cmd, cwd=cwd, check=True)


def check_python_deps():
    """Check core Python dependencies and PyTorch/CUDA status."""
    print('\n[1/4] Checking Python packages and CUDA...')
    print(f'  Python: {sys.version.split()[0]} ({sys.executable})')
    ok = True
    for mod, label in (
        ('numpy', 'numpy'),
        ('scipy', 'scipy'),
        ('cv2', 'opencv-python'),
        ('trimesh', 'trimesh'),
    ):
        try:
            m = __import__(mod)
            print(f'  [OK] {label}: {getattr(m, "__version__", "installed")}')
        except ImportError:
            print(f'  [MISSING] {label}')
            ok = False

    try:
        __import__('embreex')
        print('  [OK] embreex: installed (fast ray casting)')
    except ImportError:
        print('  [WARN] embreex: not installed (trimesh will fall back to slower CPU ray casting)')

    try:
        import torch
        cuda_ok = torch.cuda.is_available()
        print(f'  [OK] torch: {torch.__version__} (CUDA built: {torch.version.cuda}, available: {cuda_ok})')
        if cuda_ok:
            for i in range(torch.cuda.device_count()):
                props = torch.cuda.get_device_properties(i)
                vram_gb = props.total_memory / (1024 ** 3)
                print(f'       GPU {i}: {props.name} ({vram_gb:.1f} GB VRAM)')
        else:
            print('  [WARN] CUDA GPU not available; learned point trackers require a CUDA GPU.')
    except ImportError:
        print('  [MISSING] torch (install a CUDA build from https://pytorch.org/get-started/locally/)')
        ok = False
    return ok


def install_requirements():
    req = os.path.join(ROOT, 'requirements.txt')
    if not os.path.isfile(req):
        raise FileNotFoundError(req)
    _run([sys.executable, '-m', 'pip', 'install', '-r', req], cwd=ROOT)


def _dir_nonempty(path):
    return os.path.isdir(path) and any(os.scandir(path))


def setup_repos(check_only=False):
    print('\n[2/4] Checking third_party tracker repositories...')
    git = shutil.which('git')
    if not git:
        print('  [ERROR] git not found on PATH')
        return False
    os.makedirs(THIRD_PARTY, exist_ok=True)
    ok = True
    for name, info in REPOS.items():
        dest = info['dest']
        if os.path.isdir(dest):
            print(f'  [OK] {name}: {os.path.relpath(dest, ROOT)}')
            if not check_only and info['submodules'] and os.path.exists(os.path.join(dest, '.git')):
                _run([git, 'submodule', 'update', '--init', '--recursive'], cwd=dest)
        elif check_only:
            print(f'  [MISSING] {name}: expected at {os.path.relpath(dest, ROOT)}')
            ok = False
            continue
        else:
            cmd = [git, 'clone']
            if info['submodules']:
                cmd.append('--recurse-submodules')
            cmd.extend([info['url'], dest])
            _run(cmd, cwd=ROOT)

        for rel in info.get('required_subdirs', ()):
            sub_path = os.path.join(dest, rel)
            if _dir_nonempty(sub_path):
                print(f'  [OK] {name} submodule: {os.path.relpath(sub_path, ROOT)}')
            else:
                print(f'  [MISSING] {name} submodule empty or missing: {os.path.relpath(sub_path, ROOT)}')
                ok = False
    return ok


def _download_file(url, dest):
    tmp = dest + '.part'
    req = urllib.request.Request(url, headers={'User-Agent': 'MotionK-setup/1.0'})
    token = os.environ.get('HF_TOKEN') or os.environ.get('HUGGING_FACE_HUB_TOKEN')
    if token and 'huggingface.co' in url:
        req.add_header('Authorization', f'Bearer {token}')
    with urllib.request.urlopen(req, timeout=60) as resp:
        total = int(resp.headers.get('Content-Length') or 0)
        done = 0
        last_pct = -10
        with open(tmp, 'wb') as fh:
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                fh.write(chunk)
                done += len(chunk)
                if total:
                    pct = int(done * 100 / total)
                    if pct >= last_pct + 10:
                        print(f'    {pct}% ({done / (1024 ** 2):.1f} / {total / (1024 ** 2):.1f} MB)', flush=True)
                        last_pct = pct
    os.replace(tmp, dest)


def setup_weights(check_only=False, cowtracker_url=None, alltracker_url=None):
    print('\n[3/4] Checking model weights...')
    os.makedirs(WEIGHTS_DIR, exist_ok=True)
    overrides = {'cowtracker': cowtracker_url, 'alltracker': alltracker_url}
    ok = True
    for name, info in WEIGHTS.items():
        dest = info['dest']
        if os.path.isfile(dest) and os.path.getsize(dest) > 0:
            size_mb = os.path.getsize(dest) / (1024 ** 2)
            print(f'  [OK] {name}: {os.path.relpath(dest, ROOT)} ({size_mb:.1f} MB)')
            continue
        if check_only:
            print(f'  [MISSING] {name}: expected at {os.path.relpath(dest, ROOT)}')
            ok = False
            continue
        urls = [overrides[name]] if overrides[name] else list(info['urls'])
        downloaded = False
        last_err = None
        for url in urls:
            print(f'  Downloading {name} from {url} ...', flush=True)
            try:
                _download_file(url, dest)
                downloaded = True
                break
            except (urllib.error.URLError, OSError) as exc:
                last_err = exc
                print(f'  [WARN] failed ({exc})')
        if not downloaded:
            print(f'  [ERROR] Could not download {name} weights ({last_err}).')
            print(f'          Place the checkpoint manually at {os.path.relpath(dest, ROOT)} '
                  f'or pass --{name}-url <URL> (set HF_TOKEN if gated).')
            ok = False
    return ok


def check_providers_import(deep=False):
    print('\n[4/4] Checking MotionK provider imports...')
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    ok = True
    for mod in (
        'motiontrack.camera',
        'motiontrack.mesh',
        'motiontrack.segment',
        'motiontrack.validate.synth',
        'motiontrack.providers.cowtracker',
        'motiontrack.providers.alltracker',
    ):
        try:
            __import__(mod)
            print(f'  [OK] import {mod}')
        except Exception as exc:
            print(f'  [ERROR] import {mod}: {exc}')
            ok = False

    if deep and ok:
        try:
            import torch
            if not torch.cuda.is_available():
                print('  [WARN] --deep skipped: CUDA GPU is not available')
                return ok
            from motiontrack.providers import cowtracker, alltracker
            print('  [--deep] Building CoWTracker model on CUDA...', flush=True)
            cowtracker._model()
            cowtracker._MODEL = None
            torch.cuda.empty_cache()
            print('  [OK] CoWTracker model loaded on CUDA')

            print('  [--deep] Building AllTracker model on CUDA...', flush=True)
            alltracker._alltracker()
            alltracker._model = None
            torch.cuda.empty_cache()
            print('  [OK] AllTracker model loaded on CUDA')
        except Exception as exc:
            print(f'  [ERROR] --deep model load failed: {exc}')
            ok = False
    return ok


def main(argv=None):
    ap = argparse.ArgumentParser(description='MotionK first-time setup and GPU/dependency check')
    ap.add_argument('--check-only', action='store_true', help='Only verify installation; do not clone or download')
    ap.add_argument('--deep', action='store_true', help='Also load CoWTracker and AllTracker models onto CUDA')
    ap.add_argument('--install-deps', action='store_true', help='Run pip install -r requirements.txt first')
    ap.add_argument('--skip-repos', action='store_true', help='Skip cloning third_party tracker repos')
    ap.add_argument('--skip-weights', action='store_true', help='Skip downloading model weights')
    ap.add_argument('--cowtracker-url', default=None, help='Override CoWTracker checkpoint download URL')
    ap.add_argument('--alltracker-url', default=None, help='Override AllTracker checkpoint download URL')
    args = ap.parse_args(argv)

    if args.install_deps and not args.check_only:
        install_requirements()

    deps_ok = check_python_deps()
    repos_ok = True if args.skip_repos else setup_repos(check_only=args.check_only)
    weights_ok = True if args.skip_weights else setup_weights(
        check_only=args.check_only,
        cowtracker_url=args.cowtracker_url,
        alltracker_url=args.alltracker_url,
    )
    imports_ok = check_providers_import(deep=args.deep)

    all_ok = deps_ok and repos_ok and weights_ok and imports_ok
    print('\nSummary:', 'READY' if all_ok else 'INCOMPLETE (see warnings/errors above)')
    return 0 if all_ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
