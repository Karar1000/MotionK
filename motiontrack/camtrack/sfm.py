"""Camera tracking without an object mesh (P21): structure from motion on point tracks.

This is the method match-move tools use, and recent learned systems (MegaSaM, VGGT-based SLAM) still
finish with a bundle adjustment of this kind:
  1. Keyframes. Pick two with enough parallax, i.e. a homography explains the pair badly, and start
     from their essential matrix.
  2. Add the other keyframes one at a time, nearest first. Use PnP + RANSAC on points already in 3D,
     then triangulate the new points they see. Bundle-adjust as you go.
  3. Register every remaining frame against the keyframe scene, triangulate the rest, then
     bundle-adjust all cameras, all points and the focal length together with a robust loss.
     Drop outlier observations and solve once more.
If the focal length is unknown, step 1-2 runs for a few field-of-view guesses, and the lowest
reprojection error wins. Focal stays free in every bundle adjustment.
If no keyframe pair has parallax, the camera only turns (tripod / nodal pan). The solve is then
rotations + focal, with points at infinity (directions).

Conventions: OpenCV world->camera (x_c = R X + t), square pixels, principal point at the image centre
(pixel centres at integers, as in motiontrack.camera). Tracks are (N, F, 2) pixels, nan = not visible.
"""
import math
import numpy as np
import cv2
from scipy.optimize import least_squares
from scipy.sparse import coo_matrix, csr_matrix


# ---------------------------------------------------------------------------------- small helpers
def K_of(f, W, H):
    return np.array([[f, 0.0, W / 2 - 0.5], [0.0, f, H / 2 - 0.5], [0.0, 0.0, 1.0]])


def focal_of_fov(fov_deg, W):
    return W / (2.0 * math.tan(math.radians(fov_deg) / 2.0))


def rotmats(r):
    """Vectorised Rodrigues: (n,3) -> (n,3,3)."""
    r = np.asarray(r, np.float64).reshape(-1, 3)
    th = np.linalg.norm(r, axis=1)
    k = r / np.maximum(th, 1e-12)[:, None]
    Kx = np.zeros((len(r), 3, 3))
    Kx[:, 0, 1], Kx[:, 0, 2] = -k[:, 2], k[:, 1]
    Kx[:, 1, 0], Kx[:, 1, 2] = k[:, 2], -k[:, 0]
    Kx[:, 2, 0], Kx[:, 2, 1] = -k[:, 1], k[:, 0]
    s, c = np.sin(th)[:, None, None], (1 - np.cos(th))[:, None, None]
    return np.eye(3)[None] + s * Kx + c * (Kx @ Kx)


def rvec(R):
    return cv2.Rodrigues(np.asarray(R, np.float64))[0].ravel()


def _so3(M):
    U, _, Vt = np.linalg.svd(M)
    R = U @ Vt
    if np.linalg.det(R) < 0:
        U[:, -1] *= -1
        R = U @ Vt
    return R


def _visible(tracks):
    return np.all(np.isfinite(tracks), axis=2)


# ---------------------------------------------------------------------------------- bundle adjustment
def bundle_adjust(Rv, T, X, f, obs_c, obs_p, obs_uv, W, H, fix_cam=0, solve_focal=True, nodal=False,
                  f_scale=1.0, max_nfev=60, verbose=0):
    """Robust (Cauchy) bundle adjustment of cameras, points and focal length.
    Rv (C,3) rotation vectors, T (C,3) translations (ignored when nodal), X (P,3) points (directions when
    nodal), f focal px. Observations: camera index, point index, pixel (n,2). Camera `fix_cam` is held
    (gauge). Returns Rv, T, X, f, per-observation residual norms."""
    C, P = len(Rv), len(X)
    cx, cy = W / 2 - 0.5, H / 2 - 0.5
    free = np.array([c for c in range(C) if c != fix_cam], int)
    nc = 3 if nodal else 6
    cam_col = -np.ones(C, int)
    cam_col[free] = np.arange(len(free)) * nc
    n_cam = len(free) * nc
    n_x = n_cam + 3 * P + (1 if solve_focal else 0)
    Rv0, T0 = np.array(Rv, float), np.array(T, float)

    def unpack(x):
        Rv_, T_ = Rv0.copy(), T0.copy()
        cp = x[:n_cam].reshape(-1, nc)
        Rv_[free] = cp[:, :3]
        if not nodal:
            T_[free] = cp[:, 3:]
        Xp = x[n_cam:n_cam + 3 * P].reshape(P, 3)
        f_ = x[-1] if solve_focal else f
        return Rv_, T_, Xp, f_

    def resid(x):
        Rv_, T_, Xp, f_ = unpack(x)
        R = rotmats(Rv_)
        Xc = np.einsum('nij,nj->ni', R[obs_c], Xp[obs_p])
        if not nodal:
            Xc = Xc + T_[obs_c]
        z = Xc[:, 2]
        z = np.where(np.abs(z) < 1e-9, 1e-9, z)
        r = np.empty((len(obs_c), 2))
        r[:, 0] = f_ * Xc[:, 0] / z + cx - obs_uv[:, 0]
        r[:, 1] = f_ * Xc[:, 1] / z + cy - obs_uv[:, 1]
        out = r.ravel()
        if nodal:   # directions are scale-free: hold their length at 1
            out = np.r_[out, np.linalg.norm(Xp, axis=1) - 1.0]
        return out

    # exact sparse Jacobian: each observation's two rows touch its camera, its point and the focal length
    n_obs = len(obs_c)
    n_res = 2 * n_obs + (P if nodal else 0)
    fc = cam_col[obs_c] >= 0
    o = np.arange(n_obs)
    # the sparsity pattern never changes: build it once, in the order jac() emits its values
    rows, cols = [], []
    for k in range(2):
        rr = 2 * o + k
        for j in range(3):
            rows.append(rr[fc]); cols.append(cam_col[obs_c][fc] + j)
            if not nodal:
                rows.append(rr[fc]); cols.append(cam_col[obs_c][fc] + 3 + j)
            rows.append(rr); cols.append(n_cam + 3 * obs_p + j)
        if solve_focal:
            rows.append(rr); cols.append(np.full(n_obs, n_x - 1))
    if nodal:
        for j in range(3):
            rows.append(2 * n_obs + np.arange(P)); cols.append(n_cam + 3 * np.arange(P) + j)
    rows, cols = np.concatenate(rows), np.concatenate(cols)
    pattern = coo_matrix((np.arange(1, len(rows) + 1, dtype=np.float64), (rows, cols)), shape=(n_res, n_x)).tocsr()
    perm = pattern.data.astype(np.int64) - 1
    indices, indptr = pattern.indices, pattern.indptr

    def jac(x):
        Rv_, T_, Xp, f_ = unpack(x)
        R = rotmats(Rv_)
        RX = np.einsum('nij,nj->ni', R[obs_c], Xp[obs_p])
        Xc = RX if nodal else RX + T_[obs_c]
        z = Xc[:, 2]
        z = np.where(np.abs(z) < 1e-9, 1e-9, z)
        dp = np.zeros((n_obs, 2, 3))                    # d(pixel)/d(camera-space point)
        dp[:, 0, 0] = f_ / z
        dp[:, 0, 2] = -f_ * Xc[:, 0] / z ** 2
        dp[:, 1, 1] = f_ / z
        dp[:, 1, 2] = -f_ * Xc[:, 1] / z ** 2
        # d(R X)/d(rotation vector) = -[R X]x J_l(w), J_l the left Jacobian of SO(3)
        w = Rv_[obs_c]
        th = np.linalg.norm(w, axis=1)
        W_ = np.zeros((n_obs, 3, 3))
        W_[:, 0, 1], W_[:, 0, 2] = -w[:, 2], w[:, 1]
        W_[:, 1, 0], W_[:, 1, 2] = w[:, 2], -w[:, 0]
        W_[:, 2, 0], W_[:, 2, 1] = -w[:, 1], w[:, 0]
        small = th < 1e-6
        th_ = np.where(small, 1.0, th)
        a = np.where(small, 0.5, (1 - np.cos(th_)) / th_ ** 2)[:, None, None]
        b = np.where(small, 1.0 / 6.0, (th_ - np.sin(th_)) / th_ ** 3)[:, None, None]
        Jl = np.eye(3)[None] + a * W_ + b * (W_ @ W_)
        S = np.zeros((n_obs, 3, 3))
        S[:, 0, 1], S[:, 0, 2] = -RX[:, 2], RX[:, 1]
        S[:, 1, 0], S[:, 1, 2] = RX[:, 2], -RX[:, 0]
        S[:, 2, 0], S[:, 2, 1] = -RX[:, 1], RX[:, 0]
        d_rot = np.einsum('nkj,njl->nkl', dp, -np.einsum('nij,njl->nil', S, Jl))   # (n,2,3)
        d_pt = np.einsum('nkj,njl->nkl', dp, R[obs_c])                             # (n,2,3)
        vals = []
        for k in range(2):
            for j in range(3):
                vals.append(d_rot[fc, k, j])
                if not nodal:
                    vals.append(dp[fc, k, j])
                vals.append(d_pt[:, k, j])
            if solve_focal:
                vals.append(Xc[:, k] / z)
        if nodal:
            u = Xp / np.maximum(np.linalg.norm(Xp, axis=1, keepdims=True), 1e-12)
            vals.extend(u[:, j] for j in range(3))
        return csr_matrix((np.concatenate(vals)[perm], indices, indptr), shape=(n_res, n_x))

    x = np.r_[np.c_[Rv0[free], T0[free]].ravel() if not nodal else Rv0[free].ravel(),
              np.asarray(X, float).ravel(), [f] if solve_focal else []]
    # graduated robustness: a wide loss first (a bad start leaves every residual in the flat part of a
    # tight robust loss, and the solve crawls), then Cauchy at f_scale px
    med = lambda x_: float(np.median(np.linalg.norm(resid(x_)[:2 * n_obs].reshape(-1, 2), axis=1)))
    fs = max(f_scale, 2.0 * med(x))
    while True:
        sol = least_squares(resid, x, jac=jac, method='trf', loss='cauchy', f_scale=fs, x_scale='jac',
                            max_nfev=max_nfev, verbose=verbose, tr_solver='lsmr', ftol=1e-10, xtol=1e-10, gtol=1e-10)
        x = sol.x
        if fs <= f_scale:
            break
        fs = max(f_scale, min(fs / 3.0, 2.0 * med(x)))
    Rv_, T_, Xp, f_ = unpack(x)
    r = resid(x)[:2 * n_obs].reshape(-1, 2)
    return Rv_, T_, Xp, float(f_), np.linalg.norm(r, axis=1)


# ---------------------------------------------------------------------------------- geometry pieces
def _triangulate(tracks, vis, Rs, Ts, Kf, frames, pts, min_angle_deg=1.0, max_px=4.0):
    """Linear (DLT) triangulation of each point over every registered frame that sees it, checked by
    reprojection and by the widest viewing angle. Returns {point: X}."""
    out = {}
    Pm = {c: Kf @ np.c_[Rs[c], Ts[c]] for c in frames}
    centres = {c: -Rs[c].T @ Ts[c] for c in frames}
    frames = np.asarray(frames)
    for i in pts:
        fs = frames[vis[i, frames]]
        if len(fs) < 2:
            continue
        A = []
        for c in fs:
            u, v = tracks[i, c]
            A.append(u * Pm[c][2] - Pm[c][0])
            A.append(v * Pm[c][2] - Pm[c][1])
        Xh = np.linalg.svd(np.asarray(A))[2][-1]
        if abs(Xh[3]) < 1e-12:
            continue
        X = Xh[:3] / Xh[3]
        ok = True
        for c in fs:
            xc = Rs[c] @ X + Ts[c]
            if xc[2] <= 1e-6:
                ok = False; break
            uv = (Kf @ xc)[:2] / xc[2]
            if np.linalg.norm(uv - tracks[i, c]) > max_px:
                ok = False; break
        if not ok:
            continue
        rays = np.array([X - centres[c] for c in fs])
        rays /= np.linalg.norm(rays, axis=1, keepdims=True)
        cosmin = np.min(rays @ rays.T)
        if math.degrees(math.acos(np.clip(cosmin, -1, 1))) < min_angle_deg:
            continue
        out[i] = X
    return out


def _register(tracks, vis, Xs, c, Kf, guess=None, px=3.0):
    """PnP + RANSAC of frame c on triangulated points, refined by LM on the inliers."""
    ids = np.array([i for i in Xs if vis[i, c]], int)
    if len(ids) < 12:
        return None
    obj = np.array([Xs[i] for i in ids], np.float64)
    img = tracks[ids, c].astype(np.float64)
    kw = {}
    if guess is not None:
        kw = dict(useExtrinsicGuess=True, rvec=rvec(guess[0]).reshape(3, 1).copy(), tvec=guess[1].reshape(3, 1).copy())
    ok, rv, tv, inl = cv2.solvePnPRansac(obj, img, Kf, None, iterationsCount=300, reprojectionError=px,
                                         confidence=0.9999, flags=cv2.SOLVEPNP_ITERATIVE, **kw)
    if not ok or inl is None or len(inl) < 10:
        return None
    inl = inl.ravel()
    rv, tv = cv2.solvePnPRefineLM(obj[inl], img[inl], Kf, None, rv, tv)
    return cv2.Rodrigues(rv)[0], tv.ravel(), len(inl) / len(ids)


def _keyframes(vis, n_max=30):
    F = vis.shape[1]
    step = max(1, int(math.ceil((F - 1) / max(1, n_max - 1))))
    ks = list(range(0, F, step))
    if ks[-1] != F - 1:
        ks.append(F - 1)
    return ks


def _parallax(tracks, vis, a, b):
    """Median homography residual (px) of the tracks shared by frames a and b: how badly a pure
    rotation explains the pair (0 for a tripod camera), and how many tracks they share."""
    m = vis[:, a] & vis[:, b]
    n = int(m.sum())
    if n < 30:
        return 0.0, n
    p, q = tracks[m, a].astype(np.float64), tracks[m, b].astype(np.float64)
    Hm, _ = cv2.findHomography(p, q, cv2.RANSAC, 2.0)
    if Hm is None:
        return 0.0, n
    r = np.linalg.norm(cv2.perspectiveTransform(p[None], Hm)[0] - q, axis=1)
    return float(np.median(r)), n


def _best_pair(tracks, vis, ks, cap_px=12.0):
    best, info = None, []
    for ia, a in enumerate(ks):
        for b in ks[ia + 1:]:
            par, n = _parallax(tracks, vis, a, b)
            if n < 40:
                continue
            score = min(par, cap_px) * math.sqrt(n)
            info.append((a, b, par, n))
            if best is None or score > best[0]:
                best = (score, a, b, par, n)
    return best, info


# ---------------------------------------------------------------------------------- free-moving camera
def _reconstruct(tracks, vis, frames, pair, f, W, H, solve_focal=True, log=None):
    """Incremental reconstruction over `frames` (sorted indices), starting from `pair`.
    Returns dict(R, T, X {pt: xyz}, f, rms) or None."""
    Kf = K_of(f, W, H)
    a, b = pair
    m = vis[:, a] & vis[:, b]
    ids = np.where(m)[0]
    p, q = tracks[ids, a].astype(np.float64), tracks[ids, b].astype(np.float64)
    E, inl = cv2.findEssentialMat(p, q, Kf, method=cv2.RANSAC, prob=0.9999, threshold=1.0)
    if E is None or E.shape != (3, 3):
        return None
    _, R, t, inl2 = cv2.recoverPose(E, p, q, Kf, mask=inl.copy())
    Rs, Ts = {a: np.eye(3), b: R}, {a: np.zeros(3), b: t.ravel()}
    Xs = _triangulate(tracks, vis, Rs, Ts, Kf, [a, b], ids[inl2.ravel() > 0], min_angle_deg=0.5)
    if len(Xs) < 20:
        return None
    reg = [a, b]
    todo = [c for c in frames if c not in reg]
    added = 0
    while todo:
        # next frame: the unregistered one sharing most triangulated points
        counts = [(sum(1 for i in Xs if vis[i, c]), c) for c in todo]
        cnt, c = max(counts)
        if cnt < 12:
            break
        near = min(reg, key=lambda r_: abs(r_ - c))
        res = _register(tracks, vis, Xs, c, Kf, guess=(Rs[near], Ts[near]))
        todo.remove(c)
        if res is None:
            continue
        Rs[c], Ts[c] = res[0], res[1]
        reg.append(c)
        added += 1
        new = [i for i in range(len(tracks)) if i not in Xs and vis[i, c]]
        Xs.update(_triangulate(tracks, vis, Rs, Ts, Kf, sorted(reg), new))
        if added % 4 == 0 or not todo:
            Rs, Ts, Xs, f, _ = _ba_dicts(tracks, vis, Rs, Ts, Xs, f, W, H, a, solve_focal, max_nfev=25)
            Kf = K_of(f, W, H)
    Rs, Ts, Xs, f, err = _ba_dicts(tracks, vis, Rs, Ts, Xs, f, W, H, a, solve_focal, max_nfev=80)
    rms = float(np.sqrt(np.mean(np.minimum(err, 10.0) ** 2))) if len(err) else 1e9
    if log:
        log(f'    f={f:8.1f}px  frames {len(Rs)}/{len(frames)}  points {len(Xs)}  rms {rms:.3f}px')
    return dict(R=Rs, T=Ts, X=Xs, f=f, rms=rms, n_frames=len(Rs))


def _ba_dicts(tracks, vis, Rs, Ts, Xs, f, W, H, fix, solve_focal, max_nfev=60, nodal=False, drop_px=None):
    cams = sorted(Rs)
    ci = {c: k for k, c in enumerate(cams)}
    pts = sorted(Xs)
    pi = {p: k for k, p in enumerate(pts)}
    oc, op, uv = [], [], []
    cams_a = np.array(cams)
    for p in pts:
        fs = cams_a[vis[p, cams_a]]
        oc.extend(ci[c] for c in fs); op.extend([pi[p]] * len(fs)); uv.extend(tracks[p, fs])
    if not oc:
        return Rs, Ts, Xs, f, np.zeros(0)
    oc, op, uv = np.array(oc), np.array(op), np.array(uv, float)
    Rv = np.array([rvec(Rs[c]) for c in cams])
    T = np.array([Ts[c] for c in cams])
    X = np.array([Xs[p] for p in pts])
    Rv, T, X, f, err = bundle_adjust(Rv, T, X, f, oc, op, uv, W, H, fix_cam=ci[fix], solve_focal=solve_focal,
                                     nodal=nodal, max_nfev=max_nfev)
    R = rotmats(Rv)
    Rs = {c: R[ci[c]] for c in cams}
    Ts = {c: T[ci[c]] for c in cams}
    Xs = {p: X[pi[p]] for p in pts}
    return Rs, Ts, Xs, f, err


def _obs_errors(tracks, vis, Rs, Ts, Xs, f, W, H, nodal=False):
    """Per (point, frame) reprojection error over registered frames."""
    Kf = K_of(f, W, H)
    out = {}
    for p, X in Xs.items():
        for c in Rs:
            if not vis[p, c]:
                continue
            xc = Rs[c] @ X + (0 if nodal else Ts[c])
            if xc[2] <= 0:
                out[(p, c)] = 1e9; continue
            uv = (Kf @ xc)[:2] / xc[2]
            out[(p, c)] = float(np.linalg.norm(uv - tracks[p, c]))
    return out


# ---------------------------------------------------------------------------------- tripod camera
def _rot_from_h(Hm, Kf):
    M = np.linalg.inv(Kf) @ Hm @ Kf
    M /= np.cbrt(np.linalg.det(M))
    return _so3(M)


def _reconstruct_nodal(tracks, vis, frames, f, W, H, solve_focal=True, log=None):
    Kf = K_of(f, W, H)
    Ki = np.linalg.inv(Kf)
    a = frames[0]
    Rs, Ts = {a: np.eye(3)}, {a: np.zeros(3)}
    prev = a
    for c in frames[1:]:
        m = vis[:, prev] & vis[:, c]
        if m.sum() < 12:
            continue
        Hm, _ = cv2.findHomography(tracks[m, prev].astype(np.float64), tracks[m, c].astype(np.float64), cv2.RANSAC, 2.0)
        if Hm is None:
            continue
        Rs[c] = _rot_from_h(Hm, Kf) @ Rs[prev]
        Ts[c] = np.zeros(3)
        prev = c
    Xs = {}
    for p in range(len(tracks)):
        fs = [c for c in Rs if vis[p, c]]
        if len(fs) >= 2:
            d = Rs[fs[0]].T @ (Ki @ np.r_[tracks[p, fs[0]], 1.0])
            Xs[p] = d / np.linalg.norm(d)
    Rs, Ts, Xs, f, err = _ba_dicts(tracks, vis, Rs, Ts, Xs, f, W, H, a, solve_focal, max_nfev=80, nodal=True)
    rms = float(np.sqrt(np.mean(np.minimum(err, 10.0) ** 2))) if len(err) else 1e9
    if log:
        log(f'    nodal f={f:8.1f}px  frames {len(Rs)}/{len(frames)}  rms {rms:.3f}px')
    return dict(R=Rs, T=Ts, X=Xs, f=f, rms=rms, n_frames=len(Rs))


# ---------------------------------------------------------------------------------- focal length
FOV_GRID = (15.0, 22.0, 30.0, 38.0, 46.0, 55.0, 65.0, 78.0, 95.0, 115.0)


def focal_search(recon_fixed, W, log=print, xatol=0.003):
    """Unknown focal length: reprojection error of a fixed-focal reconstruction is a smooth curve with
    one minimum at the true focal (bundle adjustment alone stalls in the focal/depth valley). Scan a
    field-of-view grid, then a bounded 1D search on log(focal) between the best grid point's neighbours."""
    from scipy.optimize import minimize_scalar
    cache = {}

    def cost(logf):
        k = round(float(logf), 6)
        if k not in cache:
            r = recon_fixed(math.exp(logf))
            cache[k] = r['rms'] if r is not None else 1e3
        return cache[k]

    lf = [math.log(focal_of_fov(v, W)) for v in FOV_GRID]
    c = [cost(v) for v in lf]
    i = int(np.argmin(c))
    log('  focal scan: ' + '  '.join(f'{v:.0f}deg {x:.3f}px' for v, x in zip(FOV_GRID, c)))
    if c[i] >= 1e3:
        raise RuntimeError('camera solve failed: no field of view gave a reconstruction')
    lo, hi = lf[min(i + 1, len(lf) - 1)], lf[max(i - 1, 0)]          # focal falls as FOV grows
    res = minimize_scalar(cost, bounds=(min(lo, hi), max(lo, hi)), method='bounded', options=dict(xatol=xatol))
    f = math.exp(res.x)
    log(f'  focal search: {f:.1f}px ({math.degrees(2 * math.atan(W / 2 / f)):.2f} deg), rms {res.fun:.4f}px, '
        f'{len(cache)} reconstructions')
    return f


# ---------------------------------------------------------------------------------- public entry point

def solve_camera(tracks, W, H, focal=None, mode='auto', nodal_px=1.5, n_keyframes=30, outlier_px=3.0,
                 log=print):
    """Solve a camera from point tracks (N, F, 2), nan where a track is not visible.

    focal: pixels if known (then held fixed), else solved (FOV guesses, then free in every BA).
    mode: 'auto' (tripod if no keyframe pair shows parallax > nodal_px), 'free' or 'nodal'.
    Returns dict with R_wc (F,3,3), t_wc (F,3) (nan for frames it could not register), K (3,3), focal,
    points (N,3) (nan where not triangulated; unit directions for a tripod solve), per-frame median
    reprojection px, rms_px, mode, keyframes, the init pair and its parallax."""
    log = log or (lambda *a: None)
    tracks = np.asarray(tracks, np.float64)
    N, F = tracks.shape[:2]
    vis = _visible(tracks)
    ks = _keyframes(vis, n_keyframes)
    best, _ = _best_pair(tracks, vis, ks)
    par = best[3] if best else 0.0
    if mode == 'auto':
        mode = 'free' if (best is not None and par > nodal_px) else 'nodal'
    log(f'camera solve: {N} tracks x {F} frames, {len(ks)} keyframes, best pair parallax {par:.2f}px -> {mode}')
    nodal = mode == 'nodal'
    solve_focal = focal is None

    def recon(frames, f0, free_focal, lg=None):
        try:
            r = (_reconstruct_nodal(tracks, vis, frames, f0, W, H, free_focal, lg) if nodal else
                 _reconstruct(tracks, vis, frames, (best[1], best[2]), f0, W, H, free_focal, lg))
        except (cv2.error, np.linalg.LinAlgError, ValueError):
            return None
        return r if r is not None and r['n_frames'] >= max(3, len(frames) // 2) else None

    # 1-2: focal length (searched on fixed-focal keyframe reconstructions: shortcuts with fewer tracks or
    # free-focal starts landed 5-16% off on the ground-truth shots), then the keyframe reconstruction
    # with focal free from there
    if focal:
        rec = recon(ks, focal, False, log)
    else:
        ks_s = ks if nodal else _keyframes(vis, min(15, n_keyframes))
        rec = recon(ks, focal_search(lambda f0: recon(ks_s, f0, False), W, log), True, log)
    if rec is None:
        raise RuntimeError('camera solve failed: no reconstruction')
    Rs, Ts, Xs, f = rec['R'], rec['T'], rec['X'], rec['f']
    fix = min(Rs)

    # 3: every other frame, then all points, then the full bundle adjustment
    Kf = K_of(f, W, H)
    order = sorted(set(range(F)) - set(Rs), key=lambda c: min(abs(c - k) for k in Rs))
    for c in order:
        near = min(Rs, key=lambda r_: abs(r_ - c))
        if nodal:
            m = vis[:, near] & vis[:, c]
            if m.sum() < 12:
                continue
            Hm, _ = cv2.findHomography(tracks[m, near], tracks[m, c], cv2.RANSAC, 2.0)
            if Hm is None:
                continue
            Rs[c], Ts[c] = _rot_from_h(Hm, Kf) @ Rs[near], np.zeros(3)
        else:
            res = _register(tracks, vis, Xs, c, Kf, guess=(Rs[near], Ts[near]))
            if res is not None:
                Rs[c], Ts[c] = res[0], res[1]
    if nodal:
        Ki = np.linalg.inv(Kf)
        for p in range(N):
            if p not in Xs:
                fs = [c for c in Rs if vis[p, c]]
                if len(fs) >= 2:
                    d = Rs[fs[0]].T @ (Ki @ np.r_[tracks[p, fs[0]], 1.0])
                    Xs[p] = d / np.linalg.norm(d)
    else:
        Xs.update(_triangulate(tracks, vis, Rs, Ts, Kf, sorted(Rs), [p for p in range(N) if p not in Xs]))
    Rs, Ts, Xs, f, _ = _ba_dicts(tracks, vis, Rs, Ts, Xs, f, W, H, fix, solve_focal, max_nfev=100, nodal=nodal)

    # outliers: drop observations far off after the robust solve, solve again on what is left
    errs = _obs_errors(tracks, vis, Rs, Ts, Xs, f, W, H, nodal)
    bad = [(p, c) for (p, c), e in errs.items() if e > outlier_px]
    vis2 = vis.copy()
    for p, c in bad:
        vis2[p, c] = False
    Xs = {p: X for p, X in Xs.items() if vis2[p, sorted(Rs)].sum() >= 2}
    Rs, Ts, Xs, f, err = _ba_dicts(tracks, vis2, Rs, Ts, Xs, f, W, H, fix, solve_focal, max_nfev=100, nodal=nodal)

    R_wc = np.full((F, 3, 3), np.nan)
    t_wc = np.full((F, 3), np.nan)
    for c in Rs:
        R_wc[c], t_wc[c] = Rs[c], Ts[c]
    pts = np.full((N, 3), np.nan)
    for p, X in Xs.items():
        pts[p] = X
    errs = _obs_errors(tracks, vis2, Rs, Ts, Xs, f, W, H, nodal)
    per_frame = np.full(F, np.nan)
    for c in Rs:
        e = [v for (p, cc), v in errs.items() if cc == c]
        if e:
            per_frame[c] = float(np.median(e))
    ev = np.array(list(errs.values()))
    out = dict(R_wc=R_wc, t_wc=t_wc, K=K_of(f, W, H), focal=f, W=W, H=H, points=pts, mode=mode,
               per_frame_px=per_frame, rms_px=float(np.sqrt(np.mean(ev ** 2))) if len(ev) else None,
               median_px=float(np.median(ev)) if len(ev) else None, n_registered=len(Rs), n_points=len(Xs),
               dropped_obs=len(bad), keyframes=ks, init_pair=None if nodal else [int(best[1]), int(best[2])],
               parallax_px=par)
    log(f'camera solve done: {mode}, f={f:.1f}px, {len(Rs)}/{F} frames, {len(Xs)} points, '
        f'median {out["median_px"]:.3f}px, rms {out["rms_px"]:.3f}px, dropped {len(bad)} obs')
    return out


# ---------------------------------------------------------------------------------- world frame
def align_world(sol, origin='first_camera', known_distance=None, scene_depth=None):
    """Give the solve a Y-up world (the spec's world3d) and a scale.
    Up = the cameras' mean up direction (handheld and tripod shots are roughly level); forward =
    their mean viewing direction, levelled. Origin at the first camera. Scale from known_distance =
    (point i, point j, metres) if given, else the median point depth from the first camera is set to
    scene_depth (default 1 unit: arbitrary, and marked so). Returns a new dict (OpenCV world->camera,
    now in that world) with 'scale_source'."""
    R, t = sol['R_wc'], sol['t_wc']
    ok = np.isfinite(t[:, 0])
    Rk, tk = R[ok], t[ok]
    up = np.mean([Ri.T @ np.array([0.0, -1.0, 0.0]) for Ri in Rk], 0)
    up /= np.linalg.norm(up)
    fw = np.mean([Ri.T @ np.array([0.0, 0.0, 1.0]) for Ri in Rk], 0)
    fw -= up * (fw @ up)
    fw /= np.linalg.norm(fw)
    Z = -fw
    Xax = np.cross(up, Z)
    A = np.stack([Xax, up, Z])                      # rows: new axes in old coordinates
    c0 = -Rk[0].T @ tk[0]                          # first camera centre (old)
    pts = sol['points']
    nodal = sol['mode'] == 'nodal'
    if nodal:
        s, src = 1.0, 'none (tripod: no translation, points are directions)'
        c0 = np.zeros(3)
    elif known_distance is not None:
        i, j, metres = known_distance
        s, src = metres / np.linalg.norm(pts[i] - pts[j]), f'known distance {metres} m between points {i} and {j}'
    else:
        d = np.array([(Rk[0] @ X + tk[0])[2] for X in pts if np.all(np.isfinite(X))])
        target = 1.0 if scene_depth is None else float(scene_depth)
        s = target / np.median(d)
        src = (f'declared scene depth {target}' if scene_depth is not None
               else 'arbitrary: median point depth from the first camera = 1 unit')
    R2 = np.full_like(R, np.nan)
    t2 = np.full_like(t, np.nan)
    for c in np.where(ok)[0]:
        R2[c] = R[c] @ A.T
        t2[c] = s * (R[c] @ c0 + t[c]) if not nodal else np.zeros(3)
    P2 = pts.copy()
    fin = np.all(np.isfinite(pts), axis=1)
    P2[fin] = (pts[fin] - (0 if nodal else c0)) @ A.T * (1.0 if nodal else s)
    out = dict(sol)
    out.update(R_wc=R2, t_wc=t2, points=P2, scale=s, scale_source=src, world_from_solve=A)
    return out


def camera_centres(R_wc, t_wc):
    return -np.einsum('fji,fj->fi', R_wc, t_wc)
