"""Frame sources: image sequences or video files, resized to a working resolution, cached."""
import hashlib
import os
import numpy as np
import cv2


class FrameSource:
    """Read frames by frame number.

    pattern: printf/format pattern for an image sequence, e.g. 'dir/f{f:03d}.jpg'
    video:   path to a video file; frame number = video index + video_offset
    size:    (W, H) working resolution (None = native)
    """

    def __init__(self, frames, pattern=None, video=None, video_offset=0, size=None, cache_dir=None):
        self.frames = list(frames)
        self.pattern, self.video, self.video_offset = pattern, video, video_offset
        self.size = tuple(size) if size else None
        self.cache_dir = cache_dir
        self._rgb = {}
        self._cap = None

    def _read_native(self, f):
        if self.pattern:
            path = self.pattern.format(f=f)
            im = cv2.imread(path, cv2.IMREAD_COLOR)
            if im is None:
                raise FileNotFoundError(path)
            return im[:, :, ::-1]
        if self._cap is None:
            self._cap = cv2.VideoCapture(self.video)
        self._cap.set(cv2.CAP_PROP_POS_FRAMES, f - self.video_offset)
        ok, im = self._cap.read()
        if not ok:
            raise IOError(f"frame {f} not in {self.video}")
        return im[:, :, ::-1]

    def rgb(self, f):
        if f not in self._rgb:
            im = self._read_native(f)
            if self.size and (im.shape[1], im.shape[0]) != self.size:
                im = cv2.resize(im, self.size, interpolation=cv2.INTER_AREA)
            self._rgb[f] = np.ascontiguousarray(im)
        return self._rgb[f]

    def gray(self, f):
        return cv2.cvtColor(self.rgb(f), cv2.COLOR_RGB2GRAY)

    def cache_tag(self):
        """Stable name for this frame set's cache file: the same footage, size and frames give the same tag in every run.
        (Python's hash() of strings changes per process, which made every run write a new 469 MB copy.)"""
        src = lambda p: os.path.normcase(os.path.abspath(p)) if p else ''
        ident = repr((src(self.pattern), src(self.video), int(self.video_offset or 0), self.size, self.frames))
        return hashlib.sha1(ident.encode('utf-8')).hexdigest()[:16]

    def load_all(self):
        key = None
        if self.cache_dir:
            os.makedirs(self.cache_dir, exist_ok=True)
            key = os.path.join(self.cache_dir, f"frames_{self.cache_tag()}.npy")
            if os.path.exists(key):
                arr = np.load(key)
                for i, f in enumerate(self.frames):
                    self._rgb[f] = arr[i]
                return arr
        arr = np.stack([self.rgb(f) for f in self.frames])
        if key:
            np.save(key, arr)
        return arr
