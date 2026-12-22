"""A Studio session on disk: footage, takes and one append-only log that the agent and the person share.

  session.json   title, footage, frame range, size, fps
  events.jsonl   one JSON object per line: {id, t, who: agent|human|motionk, type, ...}
  takes/N.json   results, as the page draws them
  agent.json     how far the agent has read

Several processes write to it (the agent's tool server, the page's server, a running job), so every append
and every id goes through a lock file."""
import contextlib
import glob
import json
import os
import re
import time
from urllib.parse import urlparse

import cv2

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..'))
VIDEO = ('.mp4', '.mov', '.mkv', '.webm', '.avi', '.m4v')
IMAGE = ('.png', '.jpg', '.jpeg', '.tif', '.tiff', '.webp')
HUMAN_TYPES = ('answer', 'say', 'note', 'ignore', 'unignore', 'check', 'lens', 'approve')


def sessions_root():
    base = (os.environ.get('MOTIONK_WORKSPACE') or '').strip() or os.path.join(ROOT, 'cache')
    return os.path.join(os.path.realpath(base), 'studio')


def _write(path, obj):
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, separators=(',', ':'))
    for k in range(40):                              # Windows refuses the swap while someone reads the file
        try:
            return os.replace(tmp, path)
        except PermissionError:
            time.sleep(0.01 * (k + 1))
    raise OSError(f'could not write {path}')


def _read(path, default=None):
    for _ in range(20):
        try:
            with open(path, encoding='utf-8') as f:
                return json.load(f)
        except FileNotFoundError:
            return default
        except PermissionError:
            time.sleep(0.01)
    raise OSError(f'could not read {path}')


def _footage(source, first=None, last=None):
    """A video file, a folder of images, or a pattern (shot_*.png) -> (kind, path or files, frame numbers)."""
    if os.path.isfile(source) and source.lower().endswith(VIDEO):
        cap = cv2.VideoCapture(source)
        n, fps = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)), cap.get(cv2.CAP_PROP_FPS) or 24.0
        cap.release()
        a, b = max(0, first or 0), min(n - 1, n - 1 if last is None else last)
        return dict(kind='video', path=source, fps=round(fps, 3)), list(range(a, b + 1))
    pattern = os.path.join(source, '*') if os.path.isdir(source) else source
    files = sorted(f for f in glob.glob(pattern) if f.lower().endswith(IMAGE))
    if not files:
        raise FileNotFoundError(f'no video or images at {source}')
    num = [re.findall(r'\d+', os.path.basename(f)) for f in files]
    num = [int(n[-1]) if n else i for i, n in enumerate(num)]
    if len(set(num)) != len(num):
        num = list(range(len(files)))
    keep = [(f, n) for f, n in zip(files, num) if (first is None or n >= first) and (last is None or n <= last)]
    if not keep:
        raise ValueError(f'no frames between {first} and {last}; the footage has {num[0]} to {num[-1]}')
    return dict(kind='images', files=[f for f, _ in keep], fps=24.0), [n for _, n in keep]


class Session:
    def __init__(self, sid):
        if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,60}', sid or ''):
            raise ValueError(f'bad session id {sid!r}')
        self.id, self.dir = sid, os.path.join(sessions_root(), sid)
        self.meta = _read(os.path.join(self.dir, 'session.json'))
        if self.meta is None:
            raise KeyError(f'no session {sid!r}; open_session creates one')
        self.log = os.path.join(self.dir, 'events.jsonl')
        self.web = self.meta['source']['kind'] == 'web'

    @classmethod
    def create(cls, source, title=None, first=None, last=None, fps=None):
        if re.match(r'https?://', source, re.I):
            return cls._create_site(source, title)
        source = os.path.realpath(source) if '*' not in source else os.path.abspath(source)
        src, frames = _footage(source, first, last)
        if len(frames) < 2:
            raise ValueError('the footage has fewer than 2 frames')
        if fps:
            src['fps'] = float(fps)
        title = (title or os.path.splitext(os.path.basename(source.rstrip('/\\*')))[0] or 'Shot').strip()
        s = cls._new(title, src, frames)
        s.meta['H'], s.meta['W'] = s.image(frames[0]).shape[:2]
        s.save()
        return s

    @classmethod
    def _create_site(cls, url, title=None, size=(1440, 900)):
        host = urlparse(url).hostname
        if not host:
            raise ValueError(f'not a web address: {url}')
        src = dict(kind='web', url=url, fps=30, seconds=6.0, scroll=1500, start=1.6)
        s = cls._new(title or host.removeprefix('www.'), src, list(range(180)))
        s.meta['W'], s.meta['H'] = size
        s.save()
        return s

    @classmethod
    def _new(cls, title, src, frames):
        base = re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')[:40] or 'shot'
        os.makedirs(sessions_root(), exist_ok=True)
        for k in range(1, 1000):
            sid = base if k == 1 else f'{base}-{k}'
            try:
                os.mkdir(os.path.join(sessions_root(), sid))
                break
            except FileExistsError:
                continue
        d = os.path.join(sessions_root(), sid)
        os.makedirs(os.path.join(d, 'takes'))
        meta = dict(id=sid, title=title, source=src, frames=frames, created=time.time())
        _write(os.path.join(d, 'session.json'), meta)
        return cls(sid)

    def save(self):
        _write(os.path.join(self.dir, 'session.json'), self.meta)

    # ---- footage
    def image(self, frame):
        i, src = self.meta['frames'].index(frame), self.meta['source']
        if src['kind'] == 'images':
            img = cv2.imread(src['files'][i])
        else:
            cap = cv2.VideoCapture(src['path'])
            cap.set(cv2.CAP_PROP_POS_FRAMES, frame)
            img = cap.read()[1]
            cap.release()
        if img is None:
            raise OSError(f'could not read frame {frame}')
        return img

    def site_image(self, take, which, frame):
        img = cv2.imread(os.path.join(self.dir, take['folder'], which, f'{int(frame)}.jpg'))
        if img is None:
            raise KeyError(f'no frame {frame}')
        return img

    def grays(self):
        src = self.meta['source']
        if src['kind'] == 'images':
            return [cv2.imread(f, cv2.IMREAD_GRAYSCALE) for f in src['files']]
        want, out = self.meta['frames'], []
        cap = cv2.VideoCapture(src['path'])
        for f in range(want[-1] + 1):
            ok, img = cap.read()
            if not ok:
                break
            if f >= want[0]:
                out.append(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
        cap.release()
        if len(out) != len(want):
            raise OSError(f'the video ended after {len(out)} of {len(want)} frames')
        return out

    def jpeg(self, frame, width=1600):
        """The frame for the page, kept on disk: scrubbing asks for the same ones over and over."""
        path = os.path.join(self.dir, 'view', f'{width}_{frame}.jpg')
        if not os.path.isfile(path):
            img = self.image(frame)
            if img.shape[1] > width:
                img = cv2.resize(img, (width, round(img.shape[0] * width / img.shape[1])), interpolation=cv2.INTER_AREA)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = f'{path}.{os.getpid()}.{time.monotonic_ns()}.jpg'
            cv2.imwrite(tmp, img, [cv2.IMWRITE_JPEG_QUALITY, 90])
            with contextlib.suppress(PermissionError):
                os.replace(tmp, path)
            if os.path.isfile(tmp):
                os.remove(tmp)
        with open(path, 'rb') as f:
            return f.read()

    # ---- the shared log
    @contextlib.contextmanager
    def _lock(self):
        path, t0 = os.path.join(self.dir, '.lock'), time.time()
        while True:
            try:
                os.close(os.open(path, os.O_CREAT | os.O_EXCL))
                break
            except (FileExistsError, PermissionError):
                if time.time() - t0 > 5:             # left behind by a process that was killed
                    with contextlib.suppress(OSError):
                        os.remove(path)
                    t0 = time.time()
                time.sleep(0.005)
        try:
            yield
        finally:
            for _ in range(40):
                try:
                    os.remove(path)
                    break
                except PermissionError:
                    time.sleep(0.005)

    def events(self, after=0):
        try:
            with open(self.log, encoding='utf-8') as f:
                lines = f.read().splitlines()
        except FileNotFoundError:
            return []
        return [json.loads(l) for l in lines[after:]]

    def add(self, who, type, **data):
        with self._lock():
            n = len(self.events()) + 1
            e = dict(id=n, t=round(time.time(), 2), who=who, type=type, **data)
            with open(self.log, 'a', encoding='utf-8') as f:
                f.write(json.dumps(e, separators=(',', ':')) + '\n')
        return e

    def unread(self):
        """What the agent has not seen yet: the person's steering and finished jobs."""
        return [e for e in self.events(_read(os.path.join(self.dir, 'agent.json'), {}).get('read', 0))
                if e['who'] != 'agent' and e['type'] != 'progress']

    def mark_read(self, upto):
        _write(os.path.join(self.dir, 'agent.json'), {'read': upto})

    # ---- where things stand
    def steer(self, events=None):
        """Everything the person has decided so far, in one place, so no agent has to replay the log."""
        out = dict(ignore={}, lens_mm=None, approved_take=None, slides=[])
        for e in self.events() if events is None else events:
            if e['type'] == 'ignore':
                out['ignore'][e['id']] = dict(id=e['id'], frame=e['frame'], box=e['box'])
            elif e['type'] == 'unignore':
                out['ignore'].pop(e['target'], None)
            elif e['type'] == 'lens':
                out['lens_mm'] = e['mm']
            elif e['type'] == 'approve':
                out['approved_take'] = e['take']
            elif e['type'] == 'result':
                out['slides'] = []                   # those were about an older take
            elif e['type'] == 'check' and e['verdict'] == 'slides':
                out['slides'].append(dict(frame=e['frame'], xy=e['xy']))
        out['ignore'] = list(out['ignore'].values())
        return out

    def question(self, events=None):
        """The question the person has not answered yet, if any."""
        q = None
        for e in self.events() if events is None else events:
            if e['type'] == 'ask':
                q = e
            elif q and e['type'] == 'answer' and e.get('to') == q['id']:
                q = None
        return q

    # ---- takes
    def takes(self):
        return sorted(int(f[:-5]) for f in os.listdir(os.path.join(self.dir, 'takes')) if re.fullmatch(r'\d+\.json', f))

    def add_take(self, take):
        with self._lock():
            n = (self.takes() or [0])[-1] + 1
            _write(os.path.join(self.dir, 'takes', f'{n}.json'), dict(take, take=n))
        return n

    def take(self, n=None):
        n = n or (self.takes() or [None])[-1]
        got = _read(os.path.join(self.dir, 'takes', f'{int(n)}.json')) if n else None
        if got is None:
            raise KeyError('no result yet: run ' + ('recreate_site' if self.web else 'track_camera') + ' first' if n is None else f'no take {n}')
        return got
