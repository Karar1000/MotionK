"""Camera tracking (P21) against ground truth. CPU only, about half a minute:
    pytest tests/test_camera_track.py -v

Also on a shot rendered in Blender (needs Blender and a GPU, renders 96 frames), opt in with:
    MOTIONK_BLENDER_SHOT=1 pytest tests/test_camera_track.py -v -k rendered
"""
import math
import os
import sys

import cv2
import numpy as np
import pytest

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from motiontrack.camtrack import align_world, camera_centres, features, focal, focal_of_fov, focal_of_lens
from motiontrack.camtrack import Lens, sfm, shake, solve_camera, synth


slow = pytest.mark.slow          # skipped by `pytest -m "not slow"`: the quick check while working


def _solve(shot, **kw):
    sol = solve_camera(shot['tracks'], shot['W'], shot['H'], log=None, **kw)
    return sol, synth.compare(sol, shot)


@pytest.fixture(scope='module')
def dolly():
    shot = synth.make_shot(move='dolly_pan')
    return (shot, *_solve(shot))


def _ba_input(shot, frames, min_obs=6):
    """True cameras and points of a simulated shot, as bundle_adjust input."""
    tr = shot['tracks'][:shot['n_real'], :frames]
    vis = np.all(np.isfinite(tr), axis=2)
    pts = np.where(vis.sum(1) >= min_obs)[0]
    pi, ci = np.nonzero(vis[pts])
    return shot['R_wc'][:frames], shot['t_wc'][:frames], shot['points'][pts], ci, pi, tr[pts[pi], ci]


@pytest.mark.parametrize('nodal', [False, True])
def test_gradient_matches_finite_differences(nodal):
    shot = synth.make_shot(move='tripod_pan' if nodal else 'dolly_pan', F=12)
    R, T, X, ci, pi, uv = _ba_input(shot, 12)
    if nodal:
        X = X - camera_centres(R, T)[0]
        X = X / np.linalg.norm(X, axis=1, keepdims=True) * 1.01
    pr = sfm._Problem(ci, pi, uv, len(R), len(X), 3, (True, True, True), nodal)
    X, lens = X[pr.order], Lens(shot['K'][0, 0] * 1.05, shot['W'], shot['H'], -0.1, 0.03)

    def half_cost(d, dx):
        c = d[:pr.nk].reshape(-1, pr.nc)
        R1, T1 = R.copy(), T.copy()
        R1[pr.free] = sfm.rotmats(c[:, :3]) @ R[pr.free]
        if not nodal:
            T1[pr.free] += c[:, 3:]
        X1 = X + dx
        ln = lens.with_(f=lens.f * math.exp(d[-3]), k1=lens.k1 + d[-2], k2=lens.k2 + d[-1])
        v = 0.5 * np.sum(pr.project(R1, T1, X1, ln)[5] ** 2)
        return v + (0.5 * np.sum((np.linalg.norm(X1, axis=1) - 1) ** 2) if nodal else 0.0)

    pr.build(R, T, X, lens, np.ones(len(ci)))
    h = 1e-6
    zd, zx = np.zeros(len(pr.g)), np.zeros_like(X)
    for i in [*range(2 * pr.nc), len(zd) - 3, len(zd) - 2, len(zd) - 1]:
        e = zd.copy(); e[i] = h
        num = (half_cost(e, zx) - half_cost(-e, zx)) / (2 * h)
        assert num == pytest.approx(pr.g[i], rel=1e-4, abs=1e-2 * np.abs(pr.g).max() * 1e-2)
    for p in (0, len(X) // 2):
        for j in range(3):
            e = zx.copy(); e[p, j] = h
            num = (half_cost(zd, e) - half_cost(zd, -e)) / (2 * h)
            assert num == pytest.approx(pr.b[p, j], rel=1e-3, abs=1e-4 * np.abs(pr.b).max())


@slow
def test_focal_recovers_from_a_wrong_lens():
    """The bug this solver replaced: with an approximate inner step the adjustment stalled in the
    focal/depth valley and stayed 19% off. From a 25% wrong lens it has to reach the true one."""
    shot = synth.make_shot(move='dolly_pan', F=60)
    R, T, X, ci, pi, uv = _ba_input(shot, 60)
    f = shot['K'][0, 0]
    for wrong in (0.75, 1.25):
        r = sfm.bundle_adjust(R, T, X, Lens(f * wrong, shot['W'], shot['H']), ci, pi, uv)
        assert abs(r['lens'].f / f - 1) < 0.005, f'started {wrong}x, ended {r["lens"].f / f:.3f}x'


def test_dolly(dolly):
    _, sol, c = dolly
    assert sol['mode'] == 'free' and sol['focal_source'] == 'measured'
    assert sol['distortion'] == (0.0, 0.0) and sol['distortion_source'] == 'none needed'
    assert c['registered'] == c['frames']
    assert c['focal_err_pct'] < 0.3
    assert c['rot_deg_median'] < 0.02 and c['rot_deg_max'] < 0.05
    assert c['pos_mm_median'] < 1.0 and c['pos_mm_max'] < 4.0


@slow
@pytest.mark.parametrize('move, fov', [('orbit', 85), ('dolly_pan', 25), ('tripod_pan', 25), ('tripod_pan', 85)])
def test_other_moves_and_lenses(move, fov):
    """Narrow and wide lenses. The simulated shots open with only a handful of tracks, so this also covers
    a sparse first frame, which used to fail the whole tripod solve."""
    shot = synth.make_shot(move=move, fov_deg=fov)
    sol, c = _solve(shot)
    assert sol['mode'] == ('nodal' if move == 'tripod_pan' else 'free')
    assert c['registered'] >= 0.95 * c['frames']
    assert c['focal_err_pct'] < 0.3
    assert c['rot_deg_median'] < 0.03 and c['rot_deg_max'] < 0.3
    assert c['pos_mm_median'] < 1.0


def test_search_tracks_cover_the_picture():
    """Tracks come sorted by where they started: the first long ones alone all lay on one strip of the scene."""
    y, x = np.mgrid[10:710:35j, 10:1270:40j]
    tracks = np.repeat(np.c_[x.ravel(), y.ravel()][:, None], 20, 1)
    sub = sfm._spread(tracks, np.isfinite(tracks[..., 0]), list(range(0, 20, 4)), 90)
    assert len(sub) <= 180
    assert (tracks[sub, 0].std(0) > 0.85 * tracks[:, 0].std(0)).all()


def test_lens_model_matches_opencv():
    g = np.random.default_rng(0).uniform([0, 0], [1280, 720], (500, 2))
    for k1, k2 in ((-0.3, 0.05), (-0.1, 0.0), (0.15, -0.02)):
        lens = Lens(1000.0, 1280, 720, k1, k2)
        flat = lens.undistort(g)
        assert np.abs(lens.distort(flat) - g).max() < 1e-9
        rays = np.c_[(flat - lens.centre) / lens.f, np.ones(len(g))]
        cv = cv2.projectPoints(rays, np.zeros(3), np.zeros(3), lens.K, np.array([k1, k2, 0, 0, 0.0]))[0][:, 0]
        assert np.abs(cv - g).max() < 1e-9
    assert Lens(1000.0, 1280, 720, -0.3).r_max() == pytest.approx(1 / math.sqrt(0.9))


@slow
@pytest.mark.parametrize('move, fov, k1, k2', [('dolly_pan', 70, -0.25, 0.06), ('dolly_pan', 50, 0.1, 0.0),
                                                ('tripod_pan', 50, -0.1, 0.0), ('tripod_pan', 70, -0.25, 0.06)])
def test_bent_lens(move, fov, k1, k2):
    """Assuming a perfect lens here gave a focal length 15-50% off (once 18x) with a reprojection error that
    looked fine, and took a tripod shot for a moving camera."""
    shot = synth.make_shot(move=move, fov_deg=fov, k1=k1, k2=k2)
    sol, c = _solve(shot)
    assert sol['mode'] == ('nodal' if move == 'tripod_pan' else 'free')
    assert sol['distortion_source'] == 'measured'
    assert (sol['distortion'][1] == 0.0) == (k2 == 0.0)          # only the terms the shot asks for
    assert sol['distortion'] == pytest.approx((k1, k2), abs=0.002)
    assert c['focal_err_pct'] < 0.4 and c['lens_px_max'] < 4.0
    assert c['rot_deg_median'] < 0.02 and c['pos_mm_median'] < 1.0


@slow
def test_known_lens_is_held():
    shot = synth.make_shot(move='dolly_pan', F=48)
    mm = shot['K'][0, 0] / shot['W'] * 36.0
    sol, c = _solve(shot, focal=focal_of_lens(mm, 36.0, shot['W']), distortion=None)
    assert sol['distortion'] == (0.0, 0.0) and sol['distortion_source'] == 'assumed none'
    assert sol['focal'] == pytest.approx(shot['K'][0, 0], rel=1e-12)
    assert sol['focal_source'] == 'given' and sol['focal_sigma_pct'] is None
    assert c['rot_deg_median'] < 0.03


def _room(wall, walkers=0.0, move='dolly_pan', fov=50.0, seed=1, F=48, W=960, H=540):
    """Tracks of a room with `wall` of its points on the flat wall at the far end and `walkers` of all of them on things
    that cross the shot; each followed for 8 to 30 frames."""
    r, lens, path = np.random.default_rng(seed), Lens(focal_of_fov(fov, W), W, H), synth.camera_path(F, 24.0, move, seed=seed)
    n = 900 if fov > 25 else 9000                                          # a long lens sees few of them
    m = int(n * wall)
    side = np.c_[r.choice([-3.0, 3.0], n), r.uniform(0, 3, n), r.uniform(-9, -1, n)]
    floor = np.c_[r.uniform(-3, 3, n), np.zeros(n), r.uniform(-9, -1, n)]
    box = np.c_[r.uniform(-1.4, 1.6, n), r.uniform(0, 1, n), r.choice([-3.6, -5.1], n)]
    rest = np.where(r.random((n, 1)) < 0.35, side, np.where(r.random((n, 1)) < 0.55, floor, box))
    X = np.vstack([np.c_[r.uniform(-3, 3, m), r.uniform(0, 3, m), np.full(m, -9.0)], rest[:n - m]])
    w = r.random(n) < walkers
    X[w] = np.c_[r.uniform(-1.5, 1.5, w.sum()), r.uniform(0, 1.8, w.sum()), r.uniform(-3.6, -2.8, w.sum())]
    step = np.zeros((n, F, 3))
    step[w, :, 0] = np.linspace(0, 2.5, F) * r.choice([-1, 1], (w.sum(), 1))
    c = np.einsum('fij,nfj->nfi', path['R_wc'], X[:, None] + step) + path['t_wc']
    uv = lens.centre + lens.f * c[..., :2] / np.maximum(c[..., 2:], 0.1) + r.normal(0, 0.15, (n, F, 2))
    first, k = r.integers(-15, F, (n, 1)), np.arange(F)
    seen = (c[..., 2] > 0.1) & (uv > 0).all(2) & (uv < [W, H]).all(2) & (k >= first) & (k <= first + r.integers(8, 30, (n, 1)))
    uv[~seen] = np.nan
    return dict(tracks=uv[seen.sum(1) > 4], W=W, H=H, K=lens.K, lens=lens, R_wc=path['R_wc'], t_wc=path['t_wc'])


@pytest.mark.parametrize('wall, walkers, move, fov', [
    (0.85, 0, 'dolly_pan', 50),                                            # once called a tripod, the lens 58% off, "measured"
    pytest.param(0.95, 0, 'dolly_pan', 50, marks=slow),
    pytest.param(0.6, 0.25, 'dolly_pan', 50, marks=slow),
    pytest.param(0.7, 0, 'orbit', 50, marks=slow),
    pytest.param(0.2, 0, 'orbit', 18, marks=slow),                         # a long lens: once a mirror image, 43% off
    pytest.param(0.2, 0, 'tripod_pan', 18, marks=slow)])                   # once 39% off
def test_flat_walls_walkers_and_long_lenses(wall, walkers, move, fov):
    sol, c = _solve(_room(wall, walkers, move, fov))
    assert sol['mode'] == ('nodal' if move == 'tripod_pan' else 'free')
    assert c['registered'] == c['frames']
    assert c['focal_err_pct'] < 1.0 and c['rot_deg_max'] < 0.2 and c['pos_mm_median'] < 4.0
    assert sol['follow'] > 0.95 - walkers


def test_a_far_wall_without_depth_is_no_miss():
    """Under the right lens a distant wall has no depth to solve. Counted as a miss, that made wrong lenses win."""
    shot = _room(1.0)
    X = shot['tracks']
    cams = range(0, 48, 4)
    e = sfm._far_errors(X, np.isfinite(X[..., 0]), {c: shot['R_wc'][c] for c in cams}, {c: shot['t_wc'][c] for c in cams}, {}, shot['lens'])
    assert len(e) > 500 and np.mean(e < 0.6) > 0.99


def test_says_so_when_the_shot_cannot_show_the_lens():
    """A tripod that turns 0.05 degrees holds next to no focal information: the solve must not call it
    measured, and a hint from elsewhere must then carry it."""
    W, H, F = 1280, 720, 8
    f = focal_of_fov(40, W)
    rng = np.random.default_rng(0)
    d = np.c_[rng.uniform(-0.3, 0.3, 300), rng.uniform(-0.17, 0.17, 300), np.ones(300)]
    R = sfm.rotmats(np.c_[np.zeros(F), np.radians(np.linspace(0, 0.05, F)), np.zeros(F)])
    Xc = np.einsum('fij,nj->nfi', R, d)
    tracks = Xc[..., :2] / Xc[..., 2:] * f + [W / 2 - 0.5, H / 2 - 0.5] + rng.normal(0, 0.3, (300, F, 2))
    sol = solve_camera(tracks, W, H, log=None)
    assert sol['focal_source'] == 'inferred' and sol['focal_sigma_pct'] > 2
    hinted = solve_camera(tracks, W, H, focal_prior=(f * 1.01, 0.02), log=None)
    assert hinted['focal_source'] == 'inferred'
    assert abs(hinted['focal'] / f - 1) < 0.05


@slow
def test_good_tracks_override_a_wrong_hint(dolly):
    shot, _, _ = dolly
    _, c = _solve(shot, focal_prior=(shot['K'][0, 0] * 1.1, 0.05))
    assert c['focal_err_pct'] < 0.3


def test_world_scale_from_a_known_distance(dolly):
    shot, sol, _ = dolly
    ids = np.where(np.all(np.isfinite(sol['points'][:shot['n_real']]), axis=1))[0]
    X = shot['points']
    i, j = int(ids[0]), int(max(ids, key=lambda k: np.linalg.norm(X[k] - X[ids[0]])))
    w = align_world(sol, known_distance=(i, j, float(np.linalg.norm(X[i] - X[j]))))
    P = w['points'][ids]
    ratio = np.linalg.norm(P[1:] - P[:-1], axis=1) / np.linalg.norm(X[ids][1:] - X[ids][:-1], axis=1)
    assert np.median(ratio) == pytest.approx(1.0, abs=0.01)
    up = np.mean([R.T @ [0, -1, 0] for R in w['R_wc'] if np.isfinite(R).all()], 0)
    assert up[1] > 0.95


def test_shake_round_trip():
    """Take the shake off a simulated handheld shot, put it on the clean move, and get the shot back."""
    p = synth.camera_path(240, 24.0, 'dolly_pan')
    Rcw, c = shake.from_opencv(p['R_wc'], p['t_wc'])
    R2, t2 = shake.to_opencv(Rcw, c)
    assert np.allclose(R2, p['R_wc']) and np.allclose(t2, p['t_wc'])
    Ri, ci, _, _ = shake.split(Rcw, c, 24.0)
    prof = shake.profile(Rcw, c, 24.0)
    m = shake.edge_frames(24.0, 0.8)
    Ra, ca = shake.apply(Ri[m:-m], ci[m:-m], prof, 24.0)[:2]
    ang = np.degrees(np.linalg.norm(sfm_rotvec(np.einsum('fji,fjk->fik', Ra, Rcw[m:-m])), axis=1))
    assert ang.max() < 0.05
    assert np.linalg.norm(ca - c[m:-m], axis=1).max() < 0.001


def sfm_rotvec(R):
    return np.array([sfm.rvec(r) for r in R])


def test_lens_from_straight_lines():
    W, H = 1280, 720
    f = focal_of_fov(50, W)
    R = sfm.rotmats([[math.radians(12), math.radians(35), 0.0]])[0]
    img = np.full((H, W), 128, np.uint8)
    rng = np.random.default_rng(1)
    for k in range(90):                                      # edges along three square directions
        ax = np.eye(3)[k % 3]
        a = R @ (rng.uniform(-3, 3, 3)) + [0, 0, 7]
        b = a + R @ ax * rng.uniform(1.5, 3)
        if min(a[2], b[2]) < 1:
            continue
        p, q = [(v[:2] / v[2] * f + [W / 2 - 0.5, H / 2 - 0.5]) for v in (a, b)]
        cv2.line(img, *[tuple(int(round(t * 16)) for t in v) for v in (p, q)], int(rng.choice([20, 235])), 2, cv2.LINE_AA, 4)
    got = focal.vanishing_focal([img] * 3, W, H, log=None)
    assert got is not None and abs(got['f'] / f - 1) < 0.05


def test_video_tracks_are_subpixel():
    rng = np.random.default_rng(0)
    tex = cv2.GaussianBlur(rng.integers(0, 256, (420, 560), dtype=np.uint8), (0, 0), 2.0)
    tex = cv2.normalize(tex, None, 0, 255, cv2.NORM_MINMAX)
    shift = np.c_[np.linspace(0, 23.4, 20), np.linspace(0, -11.7, 20)]
    frames = [cv2.warpAffine(tex, np.float64([[1, 0, x - 60], [0, 1, y - 50]]), (400, 300), flags=cv2.INTER_CUBIC)
              for x, y in shift]
    tr = features.klt_tracks(frames, max_tracks=200, log=None)
    full = tr[np.all(np.isfinite(tr[..., 0]), axis=1)]
    assert len(full) > 50
    err = np.linalg.norm((full - full[:, :1]) - (shift - shift[0])[None], axis=2)
    assert np.median(err) < 0.05 and np.percentile(err, 95) < 0.2


@pytest.mark.skipif(os.environ.get('MOTIONK_BLENDER_SHOT') != '1', reason='opt in with MOTIONK_BLENDER_SHOT=1 (Blender + GPU)')
@pytest.mark.parametrize('fov, k1, k2', [(50, 0.0, 0.0), (65, -0.22, 0.05)])
def test_rendered_shot(tmp_path, fov, k1, k2):
    from motiontrack.validate import camera_shot
    camera_shot.make(str(tmp_path), 'dolly_pan', device='gpu', fov_deg=fov, k1=k1, k2=k2)
    gt = camera_shot.load_truth(str(tmp_path))
    frames, _ = features.load_gray(str(tmp_path / 'f_*.png'))
    sol = solve_camera(features.klt_tracks(frames, log=None), gt['W'], gt['H'], log=None)
    c = synth.compare(sol, gt)
    assert c['registered'] == c['frames'] and c['focal_err_pct'] < 0.3
    assert c['rot_deg_max'] < 0.05 and c['pos_mm_median'] < 3.0
