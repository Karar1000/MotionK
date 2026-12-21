"""Run the tests side by side.

  python scripts/check.py            the camera tracker's quick tests, while working on it
  python scripts/check.py --full     every test: once, before a merge
"""
import argparse
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ALONE = ('test_web_', 'test_pin_tool', 'test_mcp_server')        # browsers, ports, child processes: one after another


def collect(args):
    out = subprocess.run([sys.executable, '-m', 'pytest', '--collect-only', '-q', *args], cwd=ROOT, capture_output=True, text=True)
    return [l.strip() for l in out.stdout.splitlines() if '::' in l]


def main():
    a = argparse.ArgumentParser()
    a.add_argument('--full', action='store_true')
    a.add_argument('--jobs', type=int, default=5)
    o = a.parse_args()
    t0 = time.time()
    ids = collect(['tests'] if o.full else ['tests/test_camera_track.py', '-m', 'not slow'])
    if not ids:
        sys.exit('no tests found')
    slow = set(collect(['tests', '-m', 'slow'])) if o.full else set()
    alone = [i for i in ids if any(n in i for n in ALONE)]
    rest = sorted((i for i in ids if i not in alone), key=lambda i: i not in slow)
    n = min(o.jobs, len(rest)) if o.full else 1
    groups = [g for g in [alone] + [rest[k::n] for k in range(n)] if g]
    env = dict(os.environ, OMP_NUM_THREADS='2', OPENBLAS_NUM_THREADS='2') if o.full else None
    runs = [subprocess.Popen([sys.executable, '-m', 'pytest', '-q', '--tb=short', *g], cwd=ROOT, env=env, text=True,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT) for g in groups]
    bad = 0
    for r in runs:
        out = r.communicate()[0]
        lines = out.splitlines()
        if r.returncode:
            bad += 1
            print(out)
        print(lines[-1] if lines else 'no output')
    print(f'{"FAILED" if bad else "OK"}: {len(ids)} tests in {time.time() - t0:.0f} s')
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
