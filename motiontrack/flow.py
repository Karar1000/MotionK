"""Dense motion fields from footage (P22): how everything in the picture moves, to guide simulations.

`measure` gives a velocity per grid cell per frame, each with a confidence. `lift` puts it into the world, in metres
per second, for a solved camera (`camtrack.solve_camera`) and the plane the motion happens on; the camera's own
motion drops out. `to_spec` / `from_spec` store both kinds as `field` entities, and
`export.usd_points` hands a world field to Houdini or Blender as points with velocities.

    python -m motiontrack.flow clip.mp4 out.motionk.json
    python -m motiontrack.flow clip.mp4 out.motionk.json --usd guide.usda --fov 50 --distance 3    # locked-off camera

Runs on the CPU. The estimator is replaceable: any `flow(a, b) -> (H, W, 2)` in pixels works.
"""
import argparse
import math
import os
from dataclasses import dataclass, replace

import cv2
import numpy as np

from .spec.io import arr, new_doc

_TURN = 0.5                      # how much a motion may change from one frame to the next, as a share of its speed
_SLACK = 4.0                     # ... or this many `tol`, whichever is more
_BACKED = 0.3                    # confidence needed on both sides for one to back the other
_WINDOW = 4.0                    # sigma (px) of the neighbourhood that decides how well a pixel's motion is pinned down


@dataclass
class Field:
    """A regular grid of velocities. Cell (row, col) sits at pixel `origin + step * (col, row)`."""
    t: np.ndarray                # (F,) seconds from the first frame
    v: np.ndarray                # (F, gh, gw, 2) px/s, x right, y down; world fields: (F, gh, gw, 3) m/s
    conf: np.ndarray             # (F, gh, gw) 0-1
    size: tuple                  # (W, H) of the frames
    step: int
    fps: float
    first_frame: float = 0.0
    side: np.ndarray = None      # (F, gh, gw) where the velocity was measured: 0 around the frame, 1 after it, -1 before
    x: np.ndarray = None         # world fields only: (F, gh, gw, 3) cell positions in metres, nan where off the plane

    @property
    def origin(self):
        return (self.step - 1) / 2.0

    def pixels(self):
        """(gh, gw, 2) cell centres in pixels."""
        gh, gw = self.v.shape[1:3]
        return np.stack(np.meshgrid(np.arange(gw), np.arange(gh)), -1) * float(self.step) + self.origin


# ---------------------------------------------------------------------- estimating
def dis_flow(a, b):
    """Dense inverse search (Kroeger et al. 2016) down to full resolution, with variational refinement."""
    d = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
    d.setFinestScale(0)
    return d.calc(a, b, None)


def _gray(im):
    im = np.asarray(im)
    if im.dtype != np.uint8:
        raise ValueError('frames must be 8-bit (uint8)')
    return cv2.cvtColor(im, cv2.COLOR_RGB2GRAY) if im.ndim == 3 else im


def _confidence(a, b, ab, ba, tol):
    """How far to trust the flow `ab` at each pixel of `a`: 1 = well inside `tol` pixels, 0 = unknown.

    Two errors are added up. (1) Going there and back should end where it started; it does not where something is
    covered up. (2) The least-squares error bar of the match: image noise over the texture in the neighbourhood.
    A blank wall, or an edge seen along its length, matches anywhere and gets a large one."""
    H, W = a.shape
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    mx, my = xx + ab[..., 0], yy + ab[..., 1]
    inside = (mx >= 0) & (mx <= W - 1) & (my >= 0) & (my <= H - 1)
    back = cv2.remap(ba, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    loop2 = np.sum((ab + back) ** 2, -1)

    blur = lambda m: cv2.GaussianBlur(m, (0, 0), _WINDOW)
    fa = a.astype(np.float32)
    diff = fa - cv2.remap(b.astype(np.float32), mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    noise2 = np.maximum(blur(diff * diff) / 2, 1 / 12)           # per frame; never below 8-bit rounding
    gx, gy = cv2.Sobel(fa, cv2.CV_32F, 1, 0, scale=1 / 8), cv2.Sobel(fa, cv2.CV_32F, 0, 1, scale=1 / 8)
    xx_, yy_, xy_ = blur(gx * gx), blur(gy * gy), blur(gx * gy)
    weakest = (xx_ + yy_) / 2 - np.sqrt(((xx_ - yy_) / 2) ** 2 + xy_ ** 2)
    # Sobel lets 3/16 of the noise through as gradient; twice that also covers its random ups on a blank wall
    weakest = np.maximum(weakest - noise2 * 3 / 8, 1e-9)
    n_px = 4 * math.pi * _WINDOW ** 2
    match2 = 2 * noise2 / (weakest * n_px)
    return np.where(inside, np.exp(-(loop2 + match2) / (2 * tol * tol)), 0).astype(np.float32)


def _carries_on(f1, f0, tol):
    """Is the motion `f1` out of a frame a continuation of the motion `f0` into it? Speeding up or turning is fine."""
    d2, s2 = np.sum((f1 - f0) ** 2, -1), np.maximum(np.sum(f1 * f1, -1), np.sum(f0 * f0, -1))
    return d2 < np.maximum((_SLACK * tol) ** 2, _TURN ** 2 * s2)


def _shake(f0, c0, f1, c1):
    """The change of motion the whole picture shares, (H, W, 2) or 0: a handheld camera jerks everything at once.

    An affine fit that most of the picture's trusted points must follow; too few points (grain, a blank wall) say nothing."""
    H, W = c0.shape
    px = np.stack(np.meshgrid(np.arange(4, W, 8), np.arange(4, H, 8)), -1).reshape(-1, 2)
    x, y = px.T
    ok = (c0[y, x] > 0.5) & (c1[y, x] > 0.5)
    if ok.sum() < max(12, 0.01 * len(px)):
        return 0.0
    p, d = px[ok].astype(np.float32), (f1 - f0)[y[ok], x[ok]]
    A, inliers = cv2.estimateAffine2D(p, p + d, method=cv2.RANSAC, ransacReprojThreshold=1.0)
    if A is None or inliers.mean() < 0.5:
        return 0.0
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    return np.stack([A[0, 0] * xx + A[0, 1] * yy + A[0, 2] - xx, A[1, 0] * xx + A[1, 1] * yy + A[1, 2] - yy], -1).astype(np.float32)


class _Seen:
    """What one frame knows, per pixel: motion into it and out of it, each with a confidence (None at the clip's ends)."""

    def __init__(self, into, out, tol):
        self.into, self.out = into, out
        if into is not None and out is not None:
            (f0, c0), (f1, c1) = into, out
            self.steady = _carries_on(f1 - _shake(f0, c0, f1, c1), f0, tol)      # the same motion on both sides
            self.backed = self.steady & (np.minimum(c0, c1) > _BACKED)           # and seen well enough on both
        else:
            self.steady = self.backed = None


def _confirmed(f, c, other, sign, tol):
    """Confidence `c` of the one-sided motion `f`, kept only where the frame it leads to (`other`) carries it on."""
    if other is None or other.backed is None:
        return np.zeros_like(c)
    g = (other.into if sign > 0 else other.out)[0]               # the same step, seen from its other end
    yy, xx = np.mgrid[0:c.shape[0], 0:c.shape[1]].astype(np.float32)
    at = lambda m: cv2.remap(m, xx + sign * f[..., 0], yy + sign * f[..., 1], cv2.INTER_NEAREST, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    return c * ((at(other.backed.astype(np.uint8)) > 0) & _carries_on(f, at(g), tol))


def measure(frames, fps, step=8, masks=None, flow=dis_flow, tol=0.5, first_frame=0):
    """Dense velocities of a clip, from an iterable of uint8 frames (H, W) or (H, W, 3) RGB, read one at a time.

    Each frame looks both forward and back, so a velocity belongs to its own frame time, not to the gap between two,
    and a spot hidden on one side is still measured from the other. Film grain can match by chance once, but hardly
    twice in a row, so a motion is trusted only if it carries on over three frames, apart from a jerk the whole picture
    shares. A clip of two frames cannot be checked like that.

    `masks`: optional iterable of (H, W), one per frame, non-zero where motion counts (for example only the smoke).
    `tol`: the error in pixels at which trust starts to drop.

    A cell that two motions share reports the one that fills most of it, never their average, and its confidence is
    the share of the cell that agrees."""
    vs, cs, sides, size = [], [], [], None
    masks = iter(masks) if masks is not None else None

    def finish(before, now, after):
        """Combine motion into and out of a frame into one velocity grid. `before` / `after`: the frames around it."""
        if now.into is None or now.out is None:
            f, c = now.out or now.into
            s = np.full(c.shape, 1.0 if now.into is None else -1.0, np.float32)
            if before is not None and before.into is not None or after is not None and after.out is not None:
                c = _confirmed(f, c, after or before, s[0, 0], tol)
        else:
            (f0, c0), (f1, c1) = now.into, now.out
            both = (c1 > 0.5) & (c0 > 0.5) & now.steady
            sure = now.backed                                    # one side may be weak and still back the other
            c1 = np.where(sure, c1, _confirmed(f1, c1, after, 1, tol))
            c0 = np.where(sure, c0, _confirmed(f0, c0, before, -1, tol))
            f = np.where(both[..., None], (f1 + f0) / 2, np.where((c1 >= c0)[..., None], f1, f0))
            c = np.where(both, (c1 + c0) / 2, np.maximum(c1, c0))
            s = np.where(both, 0, np.where(c1 >= c0, 1, -1)).astype(np.float32)
        if masks is not None:
            mask = next(masks, None)
            if mask is None:
                raise ValueError(f'frame {len(vs)} of the clip (counted from 0) has no mask; masks must cover every frame')
            if np.shape(mask) != c.shape:
                raise ValueError(f'the mask of frame {len(vs)} has shape {np.shape(mask)}, the frame {c.shape}')
            c = c * (np.asarray(mask) > 0)
        h, w = c.shape[0] // step, c.shape[1] // step
        cells = lambda m: m[:h * step, :w * step].reshape(h, step, w, step, -1).swapaxes(1, 2).reshape(h, w, step * step, -1)
        f, c, s = cells(f), cells(c)[..., 0], cells(s)[..., 0]
        middle = np.median(f, axis=2)
        c = c * (np.sum((f - middle[:, :, None]) ** 2, -1) < (2 * tol) ** 2)
        total = c.sum(2)
        mean = lambda m: np.einsum('hwn,hwn->hw', m, c) / np.maximum(total, 1e-9)
        known = total > 1e-6 * step * step
        vs.append((np.where(known[..., None], np.stack([mean(f[..., 0]), mean(f[..., 1])], -1), middle) * fps).astype(np.float32))
        cs.append((total / (step * step)).astype(np.float32))
        sides.append(np.where(known, mean(s), 0).astype(np.float32))

    prev, into, older, old = None, None, None, None              # `older`, `old`: the last two frames seen from both ends
    for im in frames:
        g = _gray(im)
        if size is None:
            size = (g.shape[1], g.shape[0])
            if min(size) < max(step, 16):
                raise ValueError(f'frames of {size[0]}x{size[1]} px are too small for cells of {step} px')
        elif (g.shape[1], g.shape[0]) != size:
            raise ValueError('all frames must have the same size')
        if prev is not None:
            ab, ba = flow(prev, g), flow(g, prev)
            now = _Seen(into, (ab, _confidence(prev, g, ab, ba, tol)), tol)
            into = -ba, _confidence(g, prev, ba, ab, tol)
            if old is not None:
                finish(older, old, now)
            older, old = old, now
        prev = g
    if old is None:
        raise ValueError('a motion field needs at least two frames')
    last = _Seen(into, None, tol)
    finish(older, old, last)
    finish(old, last, None)
    return Field(t=np.arange(len(vs)) / fps, v=np.array(vs), conf=np.array(cs), size=size, step=int(step), fps=float(fps),
                 first_frame=float(first_frame), side=np.array(sides))


# ---------------------------------------------------------------------- into the world
def facing_plane(R_wc, t_wc, distance):
    """The plane square to a camera, `distance` metres in front of it: (point, normal) in the world."""
    R_wc, t_wc = np.asarray(R_wc, float), np.asarray(t_wc, float)
    n = R_wc[2]
    return -R_wc.T @ t_wc + n * distance, n


def _on_plane(px, lens, R_wc, t_wc, point, normal):
    """Where the rays through pixels `px` meet the plane; nan where they do not, or only at a grazing angle."""
    d = np.concatenate([(lens.undistort(px) - lens.centre) / lens.f, np.ones(px.shape[:-1] + (1,))], -1) @ R_wc
    eye = -R_wc.T @ t_wc
    down = d @ normal
    with np.errstate(divide='ignore', invalid='ignore'):
        s = ((point - eye) @ normal) / down
        ok = (s > 0) & (np.abs(down) > 0.03 * np.linalg.norm(d, axis=-1))
        return np.where(ok[..., None], eye + s[..., None] * d, np.nan)


def lift(field, R_wc, t_wc, lens, plane):
    """Pixel velocities -> world velocities on a plane, with the camera's own motion removed.

    `R_wc` (F, 3, 3), `t_wc` (F, 3), `lens`: as `camtrack.solve_camera` returns them, one per frame, in metres
    (`camtrack.align_world`). `plane`: (point, normal) in the world. One camera cannot see motion towards or away from
    the plane, so the result is the motion within it. Frames without a camera get confidence 0."""
    R_wc, t_wc = np.asarray(R_wc, float), np.asarray(t_wc, float)
    F = len(field.t)
    if R_wc.shape != (F, 3, 3) or t_wc.shape != (F, 3):
        raise ValueError(f'the field has {F} frames, the camera {len(R_wc)}')
    if (lens.W, lens.H) != tuple(field.size):
        raise ValueError(f'the lens is for {lens.W}x{lens.H} px, the field for {field.size[0]}x{field.size[1]}')
    point, normal = np.asarray(plane[0], float), np.asarray(plane[1], float)
    normal = normal / np.linalg.norm(normal)
    px, dt = field.pixels(), 1.0 / field.fps
    side = field.side if field.side is not None else np.zeros(field.conf.shape)
    seen = np.isfinite(t_wc).all(1) & np.isfinite(R_wc).all((1, 2))
    hit = lambda p, i: _on_plane(p, lens, R_wc[i], t_wc[i], point, normal)
    x, v = np.empty(field.v.shape[:3] + (3,)), np.empty(field.v.shape[:3] + (3,))
    for i in range(F):
        # follow each cell to where it is seen one frame later and earlier, with those frames' own cameras
        x[i] = hit(px, i) if seen[i] else np.nan
        after = (hit(px + field.v[i] * dt, i + 1) - x[i]) / dt if i + 1 < F and seen[i + 1] else None
        before = (x[i] - hit(px - field.v[i] * dt, i - 1)) / dt if i > 0 and seen[i - 1] else None
        if after is None or before is None:
            v[i] = after if after is not None else before if before is not None else np.nan
            continue
        # a velocity measured on one side only already holds that side's share of any acceleration (handheld shake):
        # it has to be lifted with the same side's camera. Weights for after / before: 1/2, 1/2 for a two-sided one
        w = ((1 + side[i]) / 2)[..., None]
        # next to the picture's edge the unused side may leave the plane
        v[i] = np.where(w > 0, w * after, 0) + np.where(w < 1, (1 - w) * before, 0)
    ok = np.isfinite(x).all(-1) & np.isfinite(v).all(-1)
    return replace(field, x=np.where(ok[..., None], x, np.nan).astype(np.float32), v=np.where(ok[..., None], v, 0).astype(np.float32),
                   conf=np.where(ok, field.conf, 0).astype(np.float32))


# ---------------------------------------------------------------------- the motion spec
def to_spec(field, doc=None, name=None, source=None, method=None):
    """Store a field as a `field` entity of a spec document (a new one, or added to `doc`, which must share its clock).

    Values run frame by frame, row by row from the top left, component by component."""
    world = field.x is not None
    name = name or ('flow_world' if world else 'flow')
    if doc is None:
        doc = new_doc(rate=field.fps, source=source or {'kind': 'video'})
        doc['clock'].update(frame_offset=field.first_frame, duration=float(field.t[-1]))
    if name in doc['entities']:
        raise ValueError(f'the document already has an entity {name!r}')
    space = 'world' if world else 'image'
    doc.setdefault('spaces', {}).setdefault(space, {'kind': 'world3d', 'up_axis': 'Y', 'meters_per_unit': 1.0} if world else
                                            {'kind': 'image', 'width': field.size[0], 'height': field.size[1]})
    gh, gw = field.v.shape[1:3]
    doc['entities'][name] = {'kind': 'field', 'space': space, 'name': name, 'grid': {
        'size': [gw, gh], 'origin_px': [field.origin, field.origin], 'step_px': field.step, 'image_px': list(field.size),
        'components': field.v.shape[-1]}}
    # on a plane we chose, the world motion is measured only as far as that choice is right
    prov = {'origin': 'inferred' if world else 'measured',
            'method': method or ('dense optical flow on a given plane, camera motion removed' if world else 'dense optical flow'),
            'confidence': round(float(field.conf.mean()), 4)}
    for prop, unit, val in (('position', 'm', field.x), ('velocity', 'm/s' if world else 'px/s', field.v), ('confidence', '1', field.conf),
                            ('side', '1', field.side)):
        if val is not None:
            doc['channels'].append({'id': f'{name}.{prop}', 'target': name, 'property': prop, 'type': 'array', 'unit': unit,
                                    'samples': {'t': field.t.copy(), 'v': np.asarray(val, np.float32).reshape(-1)},
                                    'provenance': dict(prov)})
    return doc


def from_spec(doc, name='flow'):
    """Read a field entity back."""
    ent = doc['entities'][name]
    if ent['kind'] != 'field':
        raise ValueError(f'{name!r} is a {ent["kind"]}, not a field')
    ch = {c['property']: c['samples'] for c in doc['channels'] if c['target'] == name}
    g, rate, t = ent['grid'], doc['clock']['rate'], arr(ch['velocity']['t'])
    shape = (len(t), g['size'][1], g['size'][0])
    get = lambda p, *w: arr(ch[p]['v']).astype(np.float32).reshape(shape + w) if p in ch else None
    return Field(t=t, v=get('velocity', g['components']), conf=get('confidence'), size=tuple(g['image_px']), step=g['step_px'],
                 fps=rate['num'] / rate['den'], first_frame=float(doc['clock'].get('frame_offset', 0.0)), side=get('side'), x=get('position', 3))


# ---------------------------------------------------------------------- command line
def read_video(path, start=0, count=None):
    """Yield RGB frames of a video, in order."""
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        raise FileNotFoundError(f'cannot open video {path}')
    try:
        i = 0
        while count is None or i < start + count:
            ok, im = cap.read()
            if not ok:
                break
            if i >= start:
                yield im[:, :, ::-1].copy()
            i += 1
    finally:
        cap.release()


def main(argv=None):
    ap = argparse.ArgumentParser(prog='python -m motiontrack.flow', description='footage -> dense motion field')
    ap.add_argument('video'); ap.add_argument('out', help='spec document to write (.motionk.json)')
    ap.add_argument('--step', type=int, default=8, help='cell size in pixels (default 8)')
    ap.add_argument('--start', type=int, default=0, help='first frame')
    ap.add_argument('--count', type=int, help='number of frames')
    ap.add_argument('--fps', type=float, help="override the file's frame rate")
    ap.add_argument('--usd', help='also write points with velocities (.usda, or .usdc with usd-core); needs --fov and --distance')
    ap.add_argument('--fov', type=float, help='horizontal field of view in degrees, for a camera that does not move')
    ap.add_argument('--distance', type=float, help='metres from the camera to the motion')
    ap.add_argument('--min-confidence', type=float, default=0.3, help='leave out points below this (default 0.3)')
    a = ap.parse_args(argv)
    if a.usd and not (a.fov and a.distance):
        ap.error('--usd needs --fov and --distance')
    if not os.path.isfile(a.video):
        ap.error(f'no such file: {a.video}')
    cap = cv2.VideoCapture(a.video)
    fps = a.fps or cap.get(cv2.CAP_PROP_FPS)
    cap.release()
    if not fps or not math.isfinite(fps):
        ap.error('the file states no frame rate; pass --fps')
    from .spec import save
    field = measure(read_video(a.video, a.start, a.count), fps, step=a.step, first_frame=a.start)
    doc = to_spec(field, source={'kind': 'video', 'uri': os.path.basename(a.video)})
    if a.usd:
        from .camtrack.lens import Lens
        from .export.usd_points import export_usd_points
        F = len(field.t)
        lens = Lens(field.size[0] / (2 * math.tan(math.radians(a.fov) / 2)), *field.size)
        R, t = np.diag([1.0, -1.0, -1.0]), np.zeros(3)           # at the origin of a Y-up world, looking down -Z
        world = lift(field, np.tile(R, (F, 1, 1)), np.tile(t, (F, 1)), lens, facing_plane(R, t, a.distance))
        to_spec(world, doc)
        export_usd_points(doc, a.usd, min_confidence=a.min_confidence)
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    save(doc, a.out)
    gh, gw = field.v.shape[1:3]
    print(f'{len(field.t)} frames, {gw}x{gh} cells, {100 * float((field.conf > 0.5).mean()):.0f}% of them trusted (confidence > 0.5)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
