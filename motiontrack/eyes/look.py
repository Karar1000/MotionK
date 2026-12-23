"""Look at anything that moves: one moment in full, a stretch as a strip, a detail enlarged, or several things under each other at the same times."""
from pathlib import Path

import numpy as np
from PIL import Image

from .source import Source
from .study import name, tile


def crop_of(c, w, h):
    """[x0, y0, x1, y1] in pixels, or as shares of the picture when all are at most 1."""
    if not c:
        return None
    c = [float(v) for v in c]
    if max(c) <= 1:
        c = [c[0] * w, c[1] * h, c[2] * w, c[3] * h]
    x0, y0, x1, y1 = (int(round(v)) for v in c)
    x0, x1, y0, y1 = max(0, min(x0, x1)), min(w, max(x0, x1)), max(0, min(y0, y1)), min(h, max(y0, y1))
    if x1 - x0 < 4 or y1 - y0 < 4:
        raise ValueError(f'the crop {c} is outside the {w}x{h} picture')
    return x0, y0, x1, y1


def look(sources, times, crop=None, width=None, cols=None, names=None):
    """`sources`: open Sources. Returns an image: a row of moments for each source (or a grid for one)."""
    n = len(times)
    many = len(sources) > 1
    cols = cols or (n if many else 1 if n == 1 else 2 if n <= 4 else 3 if n <= 9 else 4 if n <= 16 else 5 if n <= 30 else 6)
    pics, labels = [], []
    for k, s in enumerate(sources):
        box = crop_of(crop, s.w, s.h)
        cell = (width or 2000) // min(cols, n)
        need = cell if not box else cell * s.w / (box[2] - box[0])
        got = s.at([min(max(0., t), max(0., s.dur - 1e-3)) for t in times], int(min(s.w, max(need, 64))))
        for t, p in zip(times, got):
            if box:
                f = p.shape[1] / s.w
                p = p[int(box[1] * f):max(int(box[1] * f) + 1, int(np.ceil(box[3] * f))), int(box[0] * f):max(int(box[0] * f) + 1, int(np.ceil(box[2] * f)))]
            pics.append(p)
            labels.append((f"{(names or [chr(65 + i) for i in range(9)])[k]}  " if many else '') + f'{t:.2f}s')
    if len(pics) == 1:
        im = Image.fromarray(pics[0])
        w = min(width or 2000, 2000)
        if im.width > w or (crop and im.width < w):
            im = im.resize((w, max(1, round(im.height * w / im.width))), Image.LANCZOS)
        if im.height > 2000:
            im = im.resize((round(im.width * 2000 / im.height), 2000), Image.LANCZOS)
        return im
    return tile(pics, labels, min(cols, n), (width or 2000) // min(cols, n))


def when(times=None, first=None, last=None, every=None, count=None, dur=0.):
    """The moments to show, from whatever was given."""
    if times is not None:
        return [float(t) for t in (times if isinstance(times, (list, tuple)) else [times])]
    a, b = first or 0., min(last if last is not None else dur, dur)
    if every:
        t = np.arange(a, b + 1e-6, every)
        return [float(v) for v in t[:60]]
    k = int(count or 12)
    return [float(v) for v in (np.linspace(a, b, k + 2)[1:-1] if first is None and last is None else np.linspace(a, max(a, b - 1e-3), k))]


def run(what, out=None, times=None, first=None, last=None, every=None, count=None, crop=None, width=None, cols=None):
    what = what if isinstance(what, (list, tuple)) else [what]
    S = [Source(w) for w in what]
    try:
        im = look(S, when(times, first, last, every, count, min(s.dur for s in S)), crop, width, cols)
    finally:
        for s in S:
            s.close()
    out = Path(out or f'{name(what[0])}_look.png')
    im.save(out)
    return out
