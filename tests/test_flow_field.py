"""Dense motion fields (P22) against exact ground truth: rendered swirls, occlusion, blank areas, a moving camera."""
import math
import os
import sys

import cv2
import numpy as np
import pytest

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from motiontrack import flow, spec
from motiontrack.camtrack.lens import Lens
from motiontrack.camtrack.synth import handheld_shake, look_at
from motiontrack.camera import rodrigues
from motiontrack.export.usd_points import export_usd_points, to_usda_points

W, H, FPS = 480, 270, 24.0


def texture(w, h, seed=0):
    rng = np.random.default_rng(seed)
    a = np.zeros((h, w), np.float32)
    for s, k in ((1.5, 1.0), (4, 1.5), (12, 2.0)):
        n = cv2.GaussianBlur(rng.normal(size=(h, w)).astype(np.float32), (0, 0), s)
        a += k * n / n.std()
    return (a / a.std() * 38 + 128).astype(np.float32)


def camera_noise(im, rng, sigma=1.5):
    return np.clip(im + rng.normal(0, sigma, im.shape), 0, 255).round().astype(np.uint8)


def grid(w=W, h=H):
    return np.stack(np.meshgrid(np.arange(w), np.arange(h)), -1).astype(np.float64)


# ---------------------------------------------------------------- in the picture
def swirl_clip(F=7):
    """A vortex that speeds up, so forward and backward flow differ and only a centred estimate is right."""
    tex, rng, c = texture(W, H), np.random.default_rng(1), np.array([W / 2, H / 2])
    d = grid() - c
    spin = np.exp(-(np.linalg.norm(d, axis=-1) / 80) ** 2)
    angle = lambda i: 0.02 * i + 0.006 * i * i                   # radians at the centre, frame i
    frames = []
    for i in range(F):
        a = -angle(i) * spin                                     # where this pixel's material started
        m = (c + np.stack([np.cos(a) * d[..., 0] - np.sin(a) * d[..., 1], np.sin(a) * d[..., 0] + np.cos(a) * d[..., 1]], -1)).astype(np.float32)
        frames.append(camera_noise(cv2.remap(tex, m[..., 0], m[..., 1], cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT), rng))
    rate = lambda i: 0.02 + 0.012 * i

    def truth(px, i):                                            # px per frame
        q = px - c
        s = rate(i) * np.exp(-(np.linalg.norm(q, axis=-1) / 80) ** 2)
        return np.stack([-s * q[..., 1], s * q[..., 0]], -1)
    return frames, truth


def test_swirl_velocity_matches_the_exact_field_at_each_frame_time():
    frames, truth = swirl_clip()
    f = flow.measure(frames, FPS, step=6)
    assert f.v.shape == (7, H // 6, W // 6, 2) and f.v.dtype == np.float32
    err = np.array([np.linalg.norm(f.v[i] / FPS - truth(f.pixels(), i), axis=-1) for i in range(1, 6)])
    assert max(np.linalg.norm(truth(f.pixels(), 5), axis=-1).ravel()) > 2.5
    assert np.median(err) < 0.03 and np.percentile(err, 95) < 0.08              # px per frame
    assert (f.conf > 0.5).mean() > 0.95


def test_covered_ground_is_not_reported_as_trusted_motion():
    back, front, rng = texture(W, H, 2), texture(W, H, 3), np.random.default_rng(4)
    g, x0, vx, frames = grid(), 150, 7, []
    inside = lambda px, i: (np.abs(px[..., 0] - (x0 + vx * i)) < 50) & (np.abs(px[..., 1] - 135) < 50)
    for i in range(5):
        frames.append(camera_noise(np.where(inside(g, i), np.roll(front, vx * i, 1), back), rng))
    f = flow.measure(frames, FPS, step=5)
    px = f.pixels()
    for i in range(1, 4):
        # a cell on the outline holds both motions; it may report either, but not a blend
        moving, still = (np.linalg.norm(f.v[i] / FPS - m, axis=-1) for m in ([vx, 0], [0, 0]))
        edge = sum(inside(px + d, i).astype(int) for d in ([-2, -2], [2, -2], [-2, 2], [2, 2]))
        err = np.where(edge == 4, moving, np.where(edge == 0, still, np.minimum(moving, still)))
        trusted = f.conf[i] > 0.5
        assert trusted.mean() > 0.85
        assert (err[trusted] < 0.5).mean() > 0.985, i
        assert ((err > 2) & trusted).mean() < 0.01, i


def test_blank_areas_and_straight_edges_are_not_trusted():
    rng, tex = np.random.default_rng(5), texture(W, H, 6)
    im = np.full((H, W), 120, np.float32)
    im[:, :160] = tex[:, :160]                                   # texture | blank | one vertical edge
    im[:, 400:] = 60
    f = flow.measure([camera_noise(im, rng) for _ in range(3)], FPS, step=10)
    assert f.conf[:, 3:-3, 2:13].mean() > 0.8
    assert f.conf[:, 3:-3, 20:36].mean() < 0.05
    assert f.conf[:, 3:-3, 38:42].mean() < 0.1


@pytest.mark.parametrize('size', [0.7, 1.0])
def test_film_grain_on_an_empty_backdrop_is_not_trusted_motion(size):
    """Grain a few pixels wide is texture that is new in every frame; now and then two frames match by chance."""
    rng, frames = np.random.default_rng(11), []
    slope = np.linspace(90, 120, W, dtype=np.float32)
    for _ in range(5):
        n = cv2.GaussianBlur(rng.normal(size=(H, W)).astype(np.float32), (0, 0), size)
        frames.append(np.clip(slope + 3 * n / n.std(), 0, 255).round().astype(np.uint8))
    f = flow.measure(frames, 1.0)
    moving = (f.conf > 0.5) & (np.linalg.norm(f.v, axis=-1) > 1)
    assert moving.mean() < 0.001                                 # 2-4 % when one match is enough
    pair = flow.measure(frames[:2], 1.0)                         # two frames: nothing to check against, still an answer
    assert pair.v.shape[0] == 2


def test_masks_colour_and_bad_input():
    frames, _ = swirl_clip(3)
    m = np.zeros((H, W), np.uint8); m[:, :240] = 255
    f = flow.measure([np.repeat(a[..., None], 3, -1) for a in frames], FPS, step=8, masks=[m] * 3)
    assert f.conf[:, :, 30:].max() == 0 and f.conf[:, :, :30].mean() > 0.9
    with pytest.raises(ValueError, match='frame 2 .* no mask'):
        flow.measure(frames, FPS, masks=[m] * 2)
    with pytest.raises(ValueError, match='mask of frame 0'):
        flow.measure(frames, FPS, masks=[m[:, :100]] * 3)
    with pytest.raises(ValueError, match='two frames'):
        flow.measure(frames[:1], FPS)
    with pytest.raises(ValueError, match='same size'):
        flow.measure([frames[0], frames[1][:200]], FPS)
    with pytest.raises(ValueError, match='8-bit'):
        flow.measure([a.astype(np.float32) for a in frames], FPS)


# ---------------------------------------------------------------- in the world
def plane_shot(speed=(0.0, 0.0), F=8, k1=-0.12):
    """A wall 3 m away sliding within its own plane at `speed` (m/s), filmed handheld while the camera also moves."""
    lens = Lens(W / (2 * math.tan(math.radians(50) / 2)), W, H, k1)
    rot, pos = handheld_shake(F, FPS, seed=3)
    R, t = np.empty((F, 3, 3)), np.empty((F, 3))
    for i in range(F):
        eye = np.array([-0.3 + 0.02 * i, 1.5, 0.1 * math.sin(i / 3)])
        R0 = look_at(eye, np.array([0.2, 1.3, -3.0]))
        R[i] = rodrigues(np.radians(rot[i])) @ R0
        t[i] = -R[i] @ (eye + R0.T @ pos[i] / 1000)
    n = np.array([0.25, 0.1, 1.0]); n /= np.linalg.norm(n)
    point = np.array([0.0, 1.3, -3.0])
    ex = np.cross([0, 1, 0], n); ex /= np.linalg.norm(ex)
    ey = np.cross(n, ex)
    res, tex, rng, frames = 220.0, texture(1400, 1100, 7), np.random.default_rng(8), []
    for i in range(F):
        X = flow._on_plane(grid(), lens, R[i], t[i], point, n) - point
        u = (X @ ex - speed[0] * i / FPS) * res + 700
        v = (X @ ey - speed[1] * i / FPS) * res + 550
        frames.append(camera_noise(cv2.remap(tex, u.astype(np.float32), v.astype(np.float32), cv2.INTER_CUBIC), rng))
    return frames, R, t, lens, (point, n), speed[0] * ex + speed[1] * ey


@pytest.mark.parametrize('speed', [(0.0, 0.0), (0.5, -0.2)])
def test_camera_motion_drops_out_of_the_world_field(speed):
    frames, R, t, lens, plane, want = plane_shot(speed)
    f = flow.measure(frames, FPS, step=10)
    assert np.median(np.linalg.norm(f.v, axis=-1)) > 20          # px/s: in the picture everything moves
    w = flow.lift(f, R, t, lens, plane)
    ok = w.conf > 0.5
    assert ok.mean() > 0.85
    err = np.linalg.norm(w.v - want, axis=-1)[ok]
    assert np.median(err) < 0.004 and np.percentile(err, 95) < 0.01             # m/s, at 3 m
    assert np.abs((w.x[ok] - plane[0]) @ plane[1]).max() < 1e-5


def test_lift_handles_missing_cameras_and_cells_off_the_plane():
    frames, R, t, lens, plane, _ = plane_shot(F=5)
    f = flow.measure(frames, FPS, step=10)
    t[2] = np.nan
    w = flow.lift(f, R, t, lens, plane)
    assert w.conf[2].max() == 0 and w.conf[1].max() > 0.5 and np.isfinite(w.v).all()
    t[2] = t[1]
    floor = flow.lift(f, R, t, lens, ((0, 0, 0), (0, 1, 0)))     # rays above the horizon never reach the floor
    assert floor.conf[0, 0].max() == 0 and np.isnan(floor.x[0, 0]).all() and floor.conf[0, -1].max() > 0.5
    with pytest.raises(ValueError, match='frames'):
        flow.lift(f, R[:3], t[:3], lens, plane)
    with pytest.raises(ValueError, match='lens'):
        flow.lift(f, R, t, Lens(500, 1920, 1080), plane)


# ---------------------------------------------------------------- spec, USD, command line
@pytest.fixture(scope='module')
def world_doc():
    frames, R, t, lens, plane, _ = plane_shot((0.5, -0.2), F=4)
    f = flow.measure(frames, FPS, step=10, first_frame=100)
    w = flow.lift(f, R, t, lens, plane)
    return flow.to_spec(w, flow.to_spec(f)), f, w


def test_spec_round_trip_and_the_other_tools_cope(world_doc, tmp_path):
    doc, f, w = world_doc
    assert spec.validate(doc) == []
    p = str(tmp_path / 'f.motionk.json')
    spec.save(doc, p)
    assert os.path.getsize(p) < 20000                            # the numbers are in the .bin
    back = spec.load(p)
    assert spec.validate(back) == []
    for name, a in (('flow', f), ('flow_world', w)):
        b = flow.from_spec(back, name)
        assert np.array_equal(a.v, b.v) and np.array_equal(a.conf, b.conf) and np.array_equal(a.pixels(), b.pixels())
        assert (a.size, a.step, a.fps, a.first_frame) == (b.size, b.step, b.fps, b.first_frame)
    assert np.array_equal(w.x, flow.from_spec(back, 'flow_world').x, equal_nan=True)
    from motiontrack.export.gltf import to_gltf
    from motiontrack.export.usd import to_usda
    from motiontrack.spec import analysis, verify
    to_gltf(back); to_usda(back)
    analysis.describe_motion(back)
    assert verify.diff_specs_per_frame(doc, back)['status'] == 'pass'
    worse = spec.load(p)
    v = next(c for c in worse['channels'] if c['id'] == 'flow.velocity')['samples']
    v['v'][7] += 5
    rep = verify.diff_specs_per_frame(back, worse)
    assert rep['status'] == 'fail' and abs(rep['per_channel']['flow.velocity']['max_err'] - 5) < 1e-3
    v['v'] = v['v'][:len(v['v']) // 2]                           # another grid size
    assert not verify.diff_specs_per_frame(back, worse)['per_channel']['flow.velocity']['pass']


def test_usd_points_read_back_in_pixars_library(world_doc, tmp_path):
    pytest.importorskip('pxr')
    from pxr import Usd, UsdGeom
    doc, f, w = world_doc
    for ext in ('usda', 'usdc'):
        p = export_usd_points(doc, str(tmp_path / f'g.{ext}'), min_confidence=0.5)
        stage = Usd.Stage.Open(p)
        pts = UsdGeom.Points(stage.GetPrimAtPath('/flow_world'))
        assert (stage.GetStartTimeCode(), stage.GetEndTimeCode()) == (100, 103)
        for i in range(4):
            keep = w.conf[i] >= 0.5
            x, v = np.array(pts.GetPointsAttr().Get(100 + i)), np.array(pts.GetVelocitiesAttr().Get(100 + i))
            assert np.allclose(x, w.x[i][keep], atol=1e-5) and np.allclose(v, w.v[i][keep], atol=1e-5)
            assert len(UsdGeom.PrimvarsAPI(pts).GetPrimvar('confidence').Get(100 + i)) == keep.sum()


def test_usd_points_refuse_a_pixel_field(world_doc):
    doc, _, _ = world_doc
    with pytest.raises(ValueError, match='lift'):
        to_usda_points(doc, name='flow')
    with pytest.raises(ValueError, match='confidence'):
        to_usda_points(doc, min_confidence=1.1)


def test_command_line(tmp_path, capsys):
    frames, truth = swirl_clip(5)
    vid = str(tmp_path / 'c.avi')
    wr = cv2.VideoWriter(vid, cv2.VideoWriter_fourcc(*'MJPG'), 24.0, (W, H))
    if not wr.isOpened():
        pytest.skip('this OpenCV cannot write MJPG')
    for a in frames:
        wr.write(cv2.cvtColor(a, cv2.COLOR_GRAY2BGR))
    wr.release()
    out, usd = str(tmp_path / 'o.motionk.json'), str(tmp_path / 'o.usda')
    assert flow.main([vid, out, '--start', '1', '--count', '3', '--usd', usd, '--fov', '50', '--distance', '3']) == 0
    assert '3 frames, 60x33 cells' in capsys.readouterr().out
    doc = spec.load(out)
    f = flow.from_spec(doc)
    assert f.first_frame == 1 and np.isclose(f.fps, 24)
    err = np.linalg.norm(f.v[1] / 24 - truth(f.pixels(), 2), axis=-1)
    assert np.median(err) < 0.08                                 # after video compression
    w = flow.from_spec(doc, 'flow_world')
    assert np.nanmax(np.abs(w.x[..., 2] + 3)) < 1e-5             # 3 m in front, looking down -Z
    assert w.x[0, 0, 0, 1] > 0 > w.x[0, -1, 0, 1] and w.x[0, 0, 0, 0] < 0
    assert os.path.getsize(usd) > 1000
