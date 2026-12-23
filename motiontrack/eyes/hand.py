"""One of several helpers that draw parts of the same web page at the same time, each a program of its own.

It reads orders from stdin (one JSON line each) and answers with pieces: 8 bytes time in ms, 1 byte kind, 4 bytes length, the piece. Kinds: p a picture, x where the text stands (JSON), e an error, . done.
"""
import json
import os
import struct
import subprocess
import sys
import tempfile
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


class Hands:
    def __init__(self, page, n):
        root = str(Path(__file__).parents[2])
        env = {**os.environ, 'PYTHONPATH': os.pathsep.join([root] + ([os.environ['PYTHONPATH']] if os.environ.get('PYTHONPATH') else []))}
        spec = json.dumps({'what': page.what, 'dur': page.dur, 'fps': page.fps, 'size': [page.w, page.h], 'scroll': page.scroll})
        self.p, self.said = [], tempfile.TemporaryFile()
        for _ in range(n):
            p = subprocess.Popen([sys.executable, '-m', 'motiontrack.eyes.hand'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.said, env=env, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            self._send(p, spec)
            self.p.append(p)

    @staticmethod
    def _send(p, line):
        p.stdin.write((line + '\n').encode())
        p.stdin.flush()

    def draw(self, stretches, take, fmt='png', bite=30, seen=None):
        """Draw the page at all times (ms) in `stretches`, one for each helper; take(ms, picture) is called for each, in any order. A helper that is done takes over from whoever has most left. With `seen`, seen(ms, boxes) gets where the text stands, ten times a second."""
        n = len(stretches)
        left = [deque(list(q[x:x + bite]) for x in range(0, len(q), bite)) for q in stretches]
        lock = threading.Lock()

        def next_(i):
            with lock:
                if left[i]:
                    return left[i].popleft()
                j = max(range(n), key=lambda k: len(left[k]))
                return left[j].pop() if left[j] else None

        def one(i):
            p = self.p[i]
            while (q := next_(i)) is not None:
                self._send(p, json.dumps({'times': [float(t) for t in q], 'fmt': fmt, 'boxes': bool(seen)}))
                while True:
                    h = p.stdout.read(13)
                    if len(h) < 13:
                        self.said.seek(0)
                        raise RuntimeError('a helper that draws the page has stopped: ' + self.said.read().decode(errors='replace').strip()[-600:])
                    ms, kind, k = struct.unpack('<dcI', h)
                    b = p.stdout.read(k)
                    if kind == b'.':
                        break
                    if kind == b'e':
                        raise RuntimeError(b.decode(errors='replace'))
                    take(ms, b) if kind == b'p' else seen(ms, json.loads(b))
        with ThreadPoolExecutor(n) as ex:
            list(ex.map(one, range(n)))

    def close(self):
        for p in self.p:
            try:
                p.stdin.close()
            except OSError:
                pass
        for p in self.p:
            try:
                p.wait(8)
            except subprocess.TimeoutExpired:
                p.kill()


def main():
    from motiontrack.eyes.source import Page
    out, give = sys.stdout.buffer, threading.Lock()
    sys.stdout = sys.stderr
    spec = json.loads(sys.stdin.readline())
    page = Page(spec.pop('what'), **{**spec, 'size': tuple(spec['size'])})

    def say(ms, b, kind=b'p'):
        with give:
            out.write(struct.pack('<dcI', ms, kind, len(b)))
            out.write(b)
    for line in sys.stdin:
        q = json.loads(line)
        try:
            page._frames(q['times'], say, q['fmt'], (lambda ms, x: say(ms, json.dumps(x).encode(), b'x')) if q.get('boxes') else None)
            say(0., b'', b'.')
        except Exception as e:
            say(0., f'{type(e).__name__}: {e}'.encode()[:2000], b'e')
        out.flush()
    page.close()


if __name__ == '__main__':
    main()
