"""Ground truth for camera tracking: a static scene, a known camera path (smooth move + handheld
shake), and the point tracks a tracker would give: pixel noise, tracks that start and end, and a
few garbage tracks. Used by tests/test_camera_track.py and dev runs. No rendering: this tests the
solver, not the feature tracker (tests that the video front end keeps these numbers come separately)."""
import math
import numpy as np

from .lens import Lens


def look_at(eye, target, up=(0.0, 1.0, 0.0)):
    """OpenCV world->camera rotation for a camera at `eye` looking at `target` (y down in image)."""
    z = np.asarray(target, float) - eye
    z /= np.linalg.norm(z)
    x = np.cross(z, up)                 # camera x = right
    x /= np.linalg.norm(x)
    y = np.cross(z, x)                  # camera y = down
    return np.stack([x, y, z])


def _rot(axis, ang):
    a = np.asarray(axis, float) / np.linalg.norm(axis)
    K = np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]])
    return np.eye(3) + math.sin(ang) * K + (1 - math.cos(ang)) * K @ K


def handheld_shake(F, fps, rot_deg_rms=(0.25, 0.3, 0.12), pos_mm_rms=(3.0, 3.0, 2.0), seed=0):
    """Band-limited random shake, (F,3) rotation (pitch, yaw, roll in degrees, camera axes) and (F,3)
    translation (mm, camera axes): body sway (0.3-1 Hz), steps (1.5-2.5 Hz) and tremor (6-10 Hz),
    each axis scaled to the given RMS."""
    rng = np.random.default_rng(seed)
    t = np.arange(F) / fps
    bands = [(0.3, 1.0, 1.0), (1.5, 2.5, 0.5), (6.0, 10.0, 0.12)]

    def axis_noise(rms):
        y = np.zeros(F)
        for lo, hi, amp in bands:
            for _ in range(6):
                fr = rng.uniform(lo, hi)
                y += amp * math.sin(2 * math.pi * fr * 0) + amp * np.sin(2 * math.pi * fr * t + rng.uniform(0, 2 * math.pi))
        y -= y.mean()
        return y * (rms / (np.sqrt(np.mean(y ** 2)) + 1e-12))

    rot = np.stack([axis_noise(r) for r in rot_deg_rms], 1)
    pos = np.stack([axis_noise(r) for r in pos_mm_rms], 1)
    return rot, pos


def camera_path(F=120, fps=24.0, move='dolly_pan', shake=True, shake_scale=1.0, seed=0):
    """A known camera path in a Y-up world (metres): the intended move (smoothstep-eased) plus
    handheld shake in the camera's own axes. Returns OpenCV world->camera R_wc (F,3,3), t_wc (F,3),
    the eye and look-at target, the intent rotations, and the shake that was added (degrees about
    OpenCV camera x/y/z, mm along them)."""
    s = np.linspace(0, 1, F)
    ease = s * s * (3 - 2 * s)
    if move == 'dolly_pan':
        eye = np.c_[0.8 * ease - 0.4, 1.6 + 0.05 * ease, 0.5 - 1.5 * ease]
        tgt = np.c_[-0.6 + 1.4 * ease, np.full(F, 0.9), np.full(F, -6.0)]
    elif move == 'tripod_pan':
        eye = np.tile([0.0, 1.6, 0.5], (F, 1))
        tgt = np.c_[-2.0 + 4.0 * ease, 0.9 + 0.4 * ease, np.full(F, -6.0)]
    elif move == 'orbit':
        a = np.radians(-25 + 50 * ease)
        eye = np.c_[0.2 + 3.2 * np.sin(a), 1.5 + 0.3 * ease, -4.5 + 3.2 * np.cos(a)]
        tgt = np.tile([0.2, 0.7, -4.5], (F, 1))
    else:
        raise ValueError(move)
    R0 = np.array([look_at(e, g) for e, g in zip(eye, tgt)])
    if shake:
        sr, sp = handheld_shake(F, fps, seed=seed + 1)
        sr, sp = sr * shake_scale, sp * shake_scale
        if move == 'tripod_pan':
            sp = sp * 0.0
    else:
        sr, sp = np.zeros((F, 3)), np.zeros((F, 3))
    R_wc = np.empty((F, 3, 3))
    t_wc = np.empty((F, 3))
    for i in range(F):
        # shake in the camera's own axes (OpenCV: x right, y down, z forward); pitch about x, yaw about y
        Rs = _rot([1, 0, 0], math.radians(sr[i, 0])) @ _rot([0, 1, 0], math.radians(sr[i, 1])) @ _rot([0, 0, 1], math.radians(sr[i, 2]))
        R_wc[i] = Rs @ R0[i]
        c = eye[i] + R0[i].T @ (sp[i] / 1000.0)
        t_wc[i] = -R_wc[i] @ c
    return dict(R_wc=R_wc, t_wc=t_wc, eye=eye, target=tgt, R_intent=R0, shake_rot_deg=sr, shake_pos_mm=sp,
                move=move, fps=fps)


def scene_points(n=1500, seed=0):
    """Points on a room's floor, back and side walls, and some boxes in it (metres, y up)."""
    rng = np.random.default_rng(seed)
    k = n // 5
    floor = np.c_[rng.uniform(-3, 3, k), np.zeros(k), rng.uniform(-9, -1, k)]
    back = np.c_[rng.uniform(-3, 3, k), rng.uniform(0, 3, k), np.full(k, -9.0)]
    left = np.c_[np.full(k, -3.0), rng.uniform(0, 3, k), rng.uniform(-9, -1, k)]
    right = np.c_[np.full(k, 3.0), rng.uniform(0, 3, k), rng.uniform(-9, -1, k)]
    boxes = []
    for cx, cz, h in [(-1.0, -4.0, 0.8), (1.2, -5.5, 1.4), (0.2, -7.0, 0.5)]:
        m = (n - 4 * k) // 3
        face = rng.integers(0, 3, m)
        u, v = rng.uniform(-0.4, 0.4, m), rng.uniform(0, 1, m)
        p = np.c_[cx + u, v * h, np.full(m, cz + 0.4)]
        p[face == 1] = np.c_[np.full(m, cx + 0.4), v * h, cz + u][face == 1]
        p[face == 2] = np.c_[cx + u, np.full(m, h), cz + v * 0.8 - 0.4][face == 2]
        boxes.append(p)
    return np.vstack([floor, back, left, right] + boxes)


def make_shot(F=120, fps=24.0, W=1920, H=1080, fov_deg=50.0, move='dolly_pan', shake=True, noise_px=0.3,
              outlier_frac=0.03, seed=0, k1=0.0, k2=0.0):
    """k1, k2: radial lens distortion (camtrack.lens). fov_deg is that of the same focal length without it.
    Returns dict: tracks (N,F,2) with nan, lens, K, R_wc (F,3,3), t_wc (F,3), points (N,3), plus the
    intent path and the shake that was added (degrees / mm, camera axes)."""
    rng = np.random.default_rng(seed)
    X = scene_points(seed=seed)
    f = W / (2 * math.tan(math.radians(fov_deg) / 2))
    lens = Lens(f, W, H, k1, k2)
    K = lens.K
    path = camera_path(F, fps, move, shake=shake, seed=seed)
    R_wc, t_wc = path['R_wc'], path['t_wc']
    # project; a track lives for a random stretch while its point is in view
    N = len(X)
    Xc = np.einsum('fij,nj->nfi', R_wc, X) + t_wc[None]
    xn = Xc[..., :2] / Xc[..., 2:3]
    uv = lens.distort(xn * f + K[:2, 2])
    inview = (Xc[..., 2] > 0.2) & (np.linalg.norm(xn, axis=-1) < lens.r_max()) & (uv[..., 0] >= 0) & (uv[..., 0] <= W - 1) & (uv[..., 1] >= 0) & (uv[..., 1] <= H - 1)
    tracks = uv + rng.normal(0, noise_px, uv.shape)
    life = np.zeros((N, F), bool)
    for i in range(N):
        a = int(rng.integers(0, F))
        L = int(rng.integers(max(8, F // 6), F + 1))
        b0 = max(0, min(a, F - L))
        life[i, b0:b0 + L] = True
    vis = inview & life
    tracks[~vis] = np.nan
    # garbage tracks: wander about the image with no 3D point behind them
    n_bad = int(outlier_frac * N)
    bad = np.cumsum(rng.normal(0, 3.0, (n_bad, F, 2)), axis=1) + rng.uniform([0, 0], [W, H], (n_bad, 1, 2))
    bad_life = np.zeros((n_bad, F), bool)
    for i in range(n_bad):
        a = int(rng.integers(0, F // 2))
        bad_life[i, a:a + int(rng.integers(10, F))] = True
    bad[~bad_life] = np.nan
    tracks = np.concatenate([tracks, bad], 0)
    return dict(path, tracks=tracks, lens=lens, K=K, W=W, H=H, points=X, n_real=N)


def track_error(tracks, R_wc, t_wc, K, min_len=5):
    """How good are the tracks on their own? Triangulate each one with the TRUE cameras (linear, then
    Gauss-Newton) and return its reprojection error per observation, so tracker error can be told
    apart from solver error. Returns (per-track RMS px, all residuals px, track lengths)."""
    vis = np.all(np.isfinite(tracks), axis=2)
    Pm = np.einsum('ij,fjk->fik', K, np.concatenate([R_wc, t_wc[:, :, None]], 2))
    rms, allr, lens = [], [], []
    for i in range(len(tracks)):
        fs = np.where(vis[i])[0]
        if len(fs) < min_len:
            continue
        uv = tracks[i, fs]
        A = np.concatenate([uv[:, :1] * Pm[fs, 2] - Pm[fs, 0], uv[:, 1:] * Pm[fs, 2] - Pm[fs, 1]])
        Xh = np.linalg.svd(A)[2][-1]
        X = Xh[:3] / Xh[3]
        for _ in range(5):                                   # Gauss-Newton on the reprojection error
            Xc = np.einsum('fij,j->fi', R_wc[fs], X) + t_wc[fs]
            z = Xc[:, 2:3]
            r = (Xc[:, :2] / z * [K[0, 0], K[1, 1]] + K[:2, 2] - uv).ravel()
            J = np.zeros((len(fs), 2, 3))
            J[:, 0] = K[0, 0] * (R_wc[fs, 0] / z - Xc[:, 0:1] * R_wc[fs, 2] / z ** 2)
            J[:, 1] = K[1, 1] * (R_wc[fs, 1] / z - Xc[:, 1:2] * R_wc[fs, 2] / z ** 2)
            J = J.reshape(-1, 3)
            X = X - np.linalg.lstsq(J, r, rcond=None)[0]
        Xc = np.einsum('fij,j->fi', R_wc[fs], X) + t_wc[fs]
        e = np.linalg.norm(Xc[:, :2] / Xc[:, 2:3] * [K[0, 0], K[1, 1]] + K[:2, 2] - uv, axis=1)
        rms.append(float(np.sqrt(np.mean(e ** 2))))
        allr.append(e)
        lens.append(len(fs))
    return np.array(rms), (np.concatenate(allr) if allr else np.zeros(0)), np.array(lens)


def compare(sol, gt):
    """Similarity-align the solved cameras to ground truth, then report rotation error (deg), position
    error (mm), focal error (%) and how far apart the two lenses put the same ray (px over the frame). The world rotation comes from the camera rotations (a near-straight
    path of centres can't fix the roll about itself); scale and offset then come from the centres."""
    ok = np.isfinite(sol['t_wc'][:, 0])
    Rs, ts = sol['R_wc'][ok], sol['t_wc'][ok]
    Rg, tg = gt['R_wc'][ok], gt['t_wc'][ok]
    cs = -np.einsum('fji,fj->fi', Rs, ts)
    cg = -np.einsum('fji,fj->fi', Rg, tg)
    M = sum(Rs[i].T @ Rg[i] for i in range(len(Rs)))      # world rotation A with Rg ~ Rs A
    U, _, Vt = np.linalg.svd(M)
    A = U @ np.diag([1, 1, np.linalg.det(U @ Vt)]) @ Vt
    if sol['mode'] == 'nodal':
        pos = np.zeros(len(cs))
    else:
        Rw = A.T                                         # solve world -> gt world
        a = (cs - cs.mean(0)) @ Rw.T
        b = cg - cg.mean(0)
        s = float(np.sum(a * b) / np.sum(a * a))
        tr = cg.mean(0) - s * Rw @ cs.mean(0)
        pos = np.linalg.norm(s * cs @ Rw.T + tr - cg, axis=1) * 1000.0
    rot = []
    for i in range(len(Rs)):
        Re = Rs[i] @ A                                   # solved rotation expressed in gt world
        rot.append(math.degrees(math.acos(np.clip((np.trace(Re @ Rg[i].T) - 1) / 2, -1, 1))))
    rot = np.array(rot)
    fg = gt['K'][0, 0]
    true = gt['lens'] if 'lens' in gt else Lens(float(fg), sol['W'], sol['H'])
    lens_med, lens_max = true.offset_px(sol['lens'] if 'lens' in sol else Lens(sol['focal'], sol['W'], sol['H']))
    return dict(lens_px_median=lens_med, lens_px_max=lens_max, rot_deg_max=float(rot.max()), rot_deg_median=float(np.median(rot)),
                pos_mm_max=float(pos.max()), pos_mm_median=float(np.median(pos)),
                focal_err_pct=float(100 * abs(sol['focal'] - fg) / fg), registered=int(ok.sum()),
                frames=len(ok), median_px=sol['median_px'], rms_px=sol['rms_px'])
