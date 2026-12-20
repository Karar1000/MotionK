"""Unit tests for scripts/setup.py (P10)."""
import os
import subprocess
import sys

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
SCRIPT = os.path.join(ROOT, 'scripts', 'setup.py')


def test_setup_help():
    res = subprocess.run([sys.executable, SCRIPT, '--help'], cwd=ROOT, capture_output=True, text=True)
    assert res.returncode == 0
    assert '--check-only' in res.stdout
    assert '--install-deps' in res.stdout


def test_setup_check_only_runs():
    res = subprocess.run([sys.executable, SCRIPT, '--check-only'], cwd=ROOT, capture_output=True, text=True)
    # Return code is 0 if fully installed, 1 if incomplete — either way it must not crash
    assert res.returncode in (0, 1)
    assert '[1/4] Checking Python packages and CUDA...' in res.stdout
    assert '[4/4] Checking MotionK provider imports...' in res.stdout
    assert 'Summary:' in res.stdout
