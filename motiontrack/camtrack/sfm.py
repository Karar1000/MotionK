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
An unknown focal length is solved with everything else, from an ordinary starting lens, in every bundle
adjustment. The result says how tightly the tracks pin it (focal_sigma_pct).
If no keyframe pair has parallax, the camera only turns (tripod / nodal pan). The solve is then
rotations + focal, with points at infinity (directions).

Conventions: OpenCV world->camera (x_c = R X + t), square pixels, principal point at the image centre
(pixel centres at integers, as in motiontrack.camera). Tracks are (N, F, 2) pixels, nan = not visible.
"""
import math
import numpy as np
import cv2
from scipy.linalg import cho_factor, cho_solve
from scipy.sparse import csr_matrix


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
CHUNK = 192            # points eliminated together; each group only touches the cameras that see it


class _Problem:
    """One bundle adjustment's normal equations, points eliminated (Schur complement).

    The step is solved exactly. An iterative inner solver (scipy's lsmr, used here before) stalls in the
    focal/depth valley and stopped 19% off a focal length the tracks pin to better than 0.1%.
    Points are sorted by the frames they span and eliminated in groups, so each group's block is only
    as wide as its span: less work, and memory stays bounded on long shots."""

    def __init__(self, obs_c, obs_p, obs_uv, C, P, W, H, fix_cam, solve_focal, nodal):
        self.C, self.P, self.nodal, self.solve_focal = C, P, nodal, solve_focal
        self.nc = 3 if nodal else 6
        self.centre = np.array([W / 2 - 0.5, H / 2 - 0.5])
        obs_c, obs_p = np.asarray(obs_c, int), np.asarray(obs_p, int)
        slot = np.arange(C) - (np.arange(C) > fix_cam)          # free cameras' order; the fixed one has none
        self.free = np.array([c for c in range(C) if c != fix_cam], int)
        lo, hi = np.full(P, C), np.zeros(P, int)
        np.minimum.at(lo, obs_p, obs_c)
        np.maximum.at(hi, obs_p, obs_c)
        self.order = np.lexsort((hi, lo))                       # points by first, then last frame seen
        rank = np.empty(P, int)
        rank[self.order] = np.arange(P)
        by = np.lexsort((obs_c, rank[obs_p]))
        self.oc, self.op, self.uv = obs_c[by], rank[obs_p][by], np.asarray(obs_uv, float)[by]
        self.back = np.argsort(by)
        n = len(by)
        self.held = self.oc == fix_cam
        self.os = np.where(self.held, 0, slot[self.oc])
        one = np.ones(n)
        self.sum_p = csr_matrix((one, (self.op, np.arange(n))), shape=(P, n))
        m = ~self.held
        self.sum_c = csr_matrix((one[m], (self.os[m], np.arange(n)[m])), shape=(C - 1, n))
        start = np.r_[np.searchsorted(self.op, np.arange(P)), n]
        self.groups, self.at = [], []
        for a in range(0, P, CHUNK):
            b = min(P, a + CHUNK)
            i0, i1 = start[a], start[b]
            use = np.arange(i0, i1)[~self.held[i0:i1]]
            s = self.os[use]
            s0, s1 = (int(s.min()), int(s.max()) + 1) if len(s) else (0, 0)
            # where each observation's 3 x nc block lands in the group's (points, 3, span) array
            wide = self.nc * (s1 - s0) + 1
            at = (((self.op[use] - a)[:, None] * 3 + np.arange(3)) * wide)[:, :, None] + \
                (self.nc * (s - s0))[:, None, None] + np.arange(self.nc)
            self.groups.append((a, b, use, s0, s1))
            self.at.append(at)

    def project(self, R, T, X, f):
        RX = (R[self.oc] @ X[self.op][:, :, None])[:, :, 0]
        Xc = RX if self.nodal else RX + T[self.oc]
        z = np.where(np.abs(Xc[:, 2]) < 1e-9, 1e-9, Xc[:, 2])
        off = f * Xc[:, :2] / z[:, None]
        return RX, Xc, z, off, off + self.centre - self.uv

    def build(self, R, T, X, f, w):
        """Weighted normal equations. Unknowns: a left rotation update and a translation per free
        camera, the points, and log focal."""
        nc, nk = self.nc, self.nc * (self.C - 1)
        n, G = len(self.oc), nk + 1
        RX, Xc, z, off, r = self.project(R, T, X, f)
        dp = np.zeros((n, 2, 3))                                 # d(pixel)/d(camera-space point)
        dp[:, 0, 0] = dp[:, 1, 1] = f / z
        dp[:, :, 2] = -off / z[:, None]
        A = np.empty((n, 2, nc))                                 # d(exp(w) R X)/dw = -[R X]x
        A[:, :, 0] = dp[:, :, 2] * RX[:, 1:2] - dp[:, :, 1] * RX[:, 2:3]
        A[:, :, 1] = dp[:, :, 0] * RX[:, 2:3] - dp[:, :, 2] * RX[:, 0:1]
        A[:, :, 2] = dp[:, :, 1] * RX[:, 0:1] - dp[:, :, 0] * RX[:, 1:2]
        if not self.nodal:
            A[:, :, 3:] = dp
        B = dp @ R[self.oc]
        wr = r * w[:, None]
        wAt, wBt = (A * w[:, None, None]).transpose(0, 2, 1), (B * w[:, None, None]).transpose(0, 2, 1)
        AtA = (self.sum_c @ (wAt @ A).reshape(n, -1)).reshape(-1, nc, nc)
        AtF = self.sum_c @ (wAt @ off[:, :, None])[:, :, 0]
        H, g = np.zeros((G, G)), np.zeros(G)
        for c in range(self.C - 1):
            s = slice(nc * c, nc * c + nc)
            H[s, s] = AtA[c]
            H[s, -1] = H[-1, s] = AtF[c]
        g[:nk] = (self.sum_c @ (wAt @ r[:, :, None])[:, :, 0]).ravel()
        H[-1, -1], g[-1] = float((w[:, None] * off * off).sum()), float((wr * off).sum())
        V = (self.sum_p @ (wBt @ B).reshape(n, -1)).reshape(-1, 3, 3)
        b = self.sum_p @ (wBt @ r[:, :, None])[:, :, 0]
        ef = self.sum_p @ (wBt @ off[:, :, None])[:, :, 0]
        if self.nodal:                                           # directions are scale-free: hold length at 1
            ln = np.linalg.norm(X, axis=1, keepdims=True)
            u = X / ln
            V = V + u[:, :, None] * u[:, None, :]
            b = b + u * (ln - 1.0)
        BtA = wBt @ A
        E = []
        for (a, b_, use, s0, s1), at in zip(self.groups, self.at):
            e = np.zeros((b_ - a, 3, nc * (s1 - s0) + 1))
            e.ravel()[at] = BtA[use]
            e[:, :, -1] = ef[a:b_]
            E.append(e)
        self.H, self.g, self.V, self.b, self.E = H, g, V, b, E
        self.parts = (A, B, off, r, w)

    def add_focal_prior(self, dlog, weight):
        self.H[-1, -1] += weight
        self.g[-1] += weight * dlog

    def _cols(self, s0, s1):
        return np.r_[np.arange(self.nc * s0, self.nc * s1), len(self.g) - 1]

    def reduce(self, lam):
        """Reduced camera + focal system (S, rhs gradient) with damping lam, and V^-1."""
        eye = np.eye(3)
        Vd = self.V + (lam * np.einsum('pii->pi', self.V) + 1e-12)[:, :, None] * eye
        Vi = np.linalg.inv(Vd)
        S, gr = self.H.copy(), self.g.copy()
        S[np.diag_indices(len(S))] += lam * np.diag(self.H) + 1e-12
        for (a, b_, _, s0, s1), e in zip(self.groups, self.E):
            Y = Vi[a:b_] @ e
            k = e.shape[2]
            M = e.reshape(-1, k).T @ Y.reshape(-1, k)
            q = Y.reshape(-1, k).T @ self.b[a:b_].ravel()
            i = self.nc * s0
            j = i + k - 1
            S[i:j, i:j] -= M[:-1, :-1]
            S[i:j, -1] -= M[:-1, -1]
            S[-1, i:j] -= M[-1, :-1]
            S[-1, -1] -= M[-1, -1]
            gr[i:j] -= q[:-1]
            gr[-1] -= q[-1]
        return S, gr, Vi

    def step(self, lam):
        S, gr, Vi = self.reduce(lam)
        d = np.zeros(len(gr))
        k = len(gr) if self.solve_focal else len(gr) - 1
        d[:k] = -cho_solve(cho_factor(S[:k, :k], lower=True, check_finite=False), gr[:k], check_finite=False)
        rhs = self.b.copy()
        for (a, b_, _, s0, s1), e in zip(self.groups, self.E):
            rhs[a:b_] += e @ d[self._cols(s0, s1)]
        return d, -np.einsum('pij,pj->pi', Vi, rhs)

    def focal_sigma(self):
        """Standard error of log focal from how much each track pulls on it (cluster-robust "sandwich"
        estimate, one cluster per track). Errors along one track are not independent: a drifting track is
        wrong the same way for many frames, and counting its frames separately makes the plain
        covariance several times too confident."""
        S, _, Vi = self.reduce(1e-10)
        sc = 1.0 / np.sqrt(np.maximum(np.diag(S), 1e-30))
        e = np.zeros(len(S))
        e[-1] = 1.0
        v = sc * np.linalg.lstsq(S * sc[:, None] * sc[None], sc * e, rcond=1e-12)[0]
        A, B, off, r, w = self.parts
        vc = v[:-1].reshape(-1, self.nc)[self.os] * (~self.held)[:, None]
        pull = self.sum_p @ (w * np.einsum('nk,nk->n', np.einsum('nki,ni->nk', A, vc) + off * v[-1], r))
        Ev = np.zeros((self.P, 3))
        for (a, b_, _, s0, s1), g_ in zip(self.groups, self.E):
            Ev[a:b_] = g_ @ v[self._cols(s0, s1)]
        pull = pull - np.einsum('pi,pij,pj->p', self.b, Vi, Ev)
        return float(np.sqrt(np.sum(pull ** 2)))


def bundle_adjust(R, T, X, f, obs_c, obs_p, obs_uv, W, H, fix_cam=0, solve_focal=True, nodal=False,
                  f_scale=1.0, max_iter=50, tol=1e-6, focal_prior=None):
    """Robust (Cauchy, f_scale px) bundle adjustment of cameras, points and focal length by
    Levenberg-Marquardt with an exact step.
    R (C,3,3), T (C,3) world->camera (T ignored when nodal), X (P,3) points (directions when nodal), f
    focal px. Observations: camera index, point index, pixel (n,2). Camera `fix_cam` is held (gauge).
    focal_prior: optional (f0, sigma_log), a soft prior on log focal weighed against the measured noise.
    Returns dict(R, T, X, f, err (per observation, px), focal_sigma (of log focal, from the tracks alone;
    None if held), iters)."""
    pr = _Problem(obs_c, obs_p, obs_uv, len(R), len(X), W, H, fix_cam, solve_focal, nodal)
    R, T, X, f = np.array(R, float), np.array(T, float), np.array(X, float)[pr.order], float(f)
    prior = focal_prior if solve_focal else None

    def sq(R_, T_, X_, f_):
        return np.sum(pr.project(R_, T_, X_, f_)[4] ** 2, axis=1)

    def cost(e2_, X_, f_, s, pw):
        c = float((s * s * np.log1p(e2_ / (s * s))).sum())
        if nodal:
            c += float(((np.linalg.norm(X_, axis=1) - 1.0) ** 2).sum())
        return c + (pw * math.log(f_ / prior[0]) ** 2 if prior else 0.0)

    e2 = sq(R, T, X, f)
    iters = 0
    # graduated robustness: a wide loss first (from a bad start every residual sits in the flat part of
    # a tight robust loss), then down to f_scale px
    s = max(f_scale, 2.0 * math.sqrt(np.median(e2)))
    while True:
        # prior weight = noise variance / sigma^2 (a Rayleigh median is 1.177 sigma)
        pw = max(float(np.median(e2)) / 1.386, 1e-4) / prior[1] ** 2 if prior else 0.0
        lam, c0 = 1e-4, cost(e2, X, f, s, pw)
        last = s <= f_scale
        for _ in range(max_iter):
            pr.build(R, T, X, f, 1.0 / (1.0 + e2 / (s * s)))
            if prior:
                pr.add_focal_prior(math.log(f / prior[0]), pw)
            iters += 1
            gain = 0.0
            for _try in range(10):
                try:
                    d, dx = pr.step(lam)
                except np.linalg.LinAlgError:
                    lam = max(lam * 10.0, 1e-8)
                    continue
                cd = d[:-1].reshape(-1, pr.nc)
                R1, T1 = R.copy(), T.copy()
                R1[pr.free] = rotmats(cd[:, :3]) @ R[pr.free]
                if not nodal:
                    T1[pr.free] += cd[:, 3:]
                X1, f1 = X + dx, f * math.exp(min(0.3, max(-0.3, d[-1])))
                e21 = sq(R1, T1, X1, f1)
                c1 = cost(e21, X1, f1, s, pw)
                if np.isfinite(c1) and c1 < c0:
                    gain = (c0 - c1) / c0
                    R, T, X, f, e2, c0 = R1, T1, X1, f1, e21, c1
                    lam = max(lam / 10.0, 1e-10)
                    break
                lam = max(lam * 10.0, 1e-8)
            if gain < (tol if last else 1e-3):                  # the wide stages only need to get close
                break
        if last:
            break
        s = max(f_scale, min(s / 3.0, 2.0 * math.sqrt(np.median(e2))))
    sig = None
    if solve_focal:
        pr.build(R, T, X, f, 1.0 / (1.0 + e2 / (s * s)))
        sig = pr.focal_sigma()
    X_out = np.empty_like(X)
    X_out[pr.order] = X
    return dict(R=R, T=T, X=X_out, f=f, err=np.sqrt(e2)[pr.back], focal_sigma=sig, iters=iters)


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
def _reconstruct(tracks, vis, frames, pair, f, W, H, solve_focal=True, log=None, outlier_px=3.0, prior=None):
    """Incremental reconstruction over `frames` (sorted indices), starting from `pair`. Inliers are
    chosen again after every bundle adjustment. Returns dict(R, T, X {pt: xyz}, f, score, n_frames, vis
    (observations kept)) or None."""
    vis0, vis = vis, vis.copy()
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
            Rs, Ts, Xs, f, _ = _adjust(tracks, vis, Rs, Ts, Xs, f, W, H, a, solve_focal, prior=prior, tol=1e-4)
            _select_inliers(tracks, vis0, vis, Rs, Ts, Xs, f, W, H, outlier_px)
            Kf = K_of(f, W, H)
    score = robust_score(tracks, vis0, Rs, Ts, Xs, f, W, H)
    if log:
        log(f'    f={f:8.1f}px  frames {len(Rs)}/{len(frames)}  points {len(Xs)}  score {score:.3f}px')
    return dict(R=Rs, T=Ts, X=Xs, f=f, score=score, n_frames=len(Rs), vis=vis)


def _adjust(tracks, vis, Rs, Ts, Xs, f, W, H, fix, solve_focal, nodal=False, prior=None, **kw):
    """Bundle-adjust the registered frames and points (dicts by frame / track). Returns Rs, Ts, Xs, f, sigma."""
    cams, pts = np.array(sorted(Rs)), np.array(sorted(Xs))
    if not len(pts):
        return Rs, Ts, Xs, f, None
    pi, ci = np.nonzero(vis[np.ix_(pts, cams)])
    if len(np.unique(pi)) < len(pts):                            # a point nobody sees any more
        pts = pts[np.unique(pi)]
        pi, ci = np.nonzero(vis[np.ix_(pts, cams)])
    r = bundle_adjust([Rs[c] for c in cams], [Ts[c] for c in cams], [Xs[p] for p in pts], f, ci, pi,
                      tracks[pts[pi], cams[ci]], W, H, fix_cam=int(np.searchsorted(cams, fix)),
                      solve_focal=solve_focal, nodal=nodal, focal_prior=prior, **kw)
    return ({c: r['R'][k] for k, c in enumerate(cams.tolist())}, {c: r['T'][k] for k, c in enumerate(cams.tolist())},
            {p: r['X'][k] for k, p in enumerate(pts.tolist())}, r['f'], r['focal_sigma'])


def _obs_errors(tracks, vis, Rs, Ts, Xs, f, W, H, nodal=False):
    """Reprojection error of every visible observation of the points in Xs over the registered frames.
    Returns (track index, frame, px) arrays; a point behind the camera counts as 1e9 px."""
    if not Xs or not Rs:
        return np.zeros(0, int), np.zeros(0, int), np.zeros(0)
    cams, pts = np.array(sorted(Rs)), np.array(sorted(Xs))
    R = np.array([Rs[c] for c in cams])
    T = np.zeros((len(cams), 3)) if nodal else np.array([Ts[c] for c in cams])
    X = np.array([Xs[p] for p in pts])
    pi, ci = np.nonzero(vis[np.ix_(pts, cams)])
    Xc = np.einsum('nij,nj->ni', R[ci], X[pi]) + T[ci]
    z = Xc[:, 2]
    uv = f * Xc[:, :2] / np.where(np.abs(z) < 1e-12, 1e-12, z)[:, None] + [W / 2 - 0.5, H / 2 - 0.5]
    e = np.linalg.norm(uv - tracks[pts[pi], cams[ci]], axis=1)
    e[z <= 0] = 1e9
    return pts[pi], cams[ci], e


def _select_inliers(tracks, vis_all, vis, Rs, Ts, Xs, f, W, H, px, nodal=False):
    """Decide the inliers again from ALL observations, as the solve now stands: drop those more than `px`
    off, and take back the ones that fit after all (an observation judged while the focal length was still
    wrong deserves a second look). Points left with fewer than two observations go. Changes vis and Xs in
    place; returns how many observations changed side."""
    p, c, e = _obs_errors(tracks, vis_all, Rs, Ts, Xs, f, W, H, nodal)
    ok = e <= px
    changed = int((vis[p, c] != ok).sum())
    vis[p, c] = ok
    cams = np.array(sorted(Rs))
    for q in [q for q in Xs if vis[q, cams].sum() < 2]:
        del Xs[q]
    return changed


def robust_score(tracks, vis_all, Rs, Ts, Xs, f, W, H, nodal=False, clip_px=2.0):
    """Truncated reprojection rms over every observation of the triangulated points, outliers included
    (MSAC-style): a bad track counts, but at most clip_px per frame. Comparable between solves."""
    e = _obs_errors(tracks, vis_all, Rs, Ts, Xs, f, W, H, nodal)[2]
    return float(np.sqrt(np.mean(np.minimum(e, clip_px) ** 2))) if len(e) else 1e9


# ---------------------------------------------------------------------------------- tripod camera
def _rot_from_h(Hm, Kf):
    M = np.linalg.inv(Kf) @ Hm @ Kf
    M /= np.cbrt(np.linalg.det(M))
    return _so3(M)


def _reconstruct_nodal(tracks, vis, frames, f, W, H, solve_focal=True, log=None, outlier_px=3.0, prior=None):
    Kf = K_of(f, W, H)
    Ki = np.linalg.inv(Kf)
    # start at the keyframe with the most tracks and chain outward both ways: a sparse first frame must
    # not decide whether the shot solves
    k0 = int(np.argmax(vis[:, frames].sum(0)))
    a = frames[k0]
    Rs, Ts = {a: np.eye(3)}, {a: np.zeros(3)}
    for side in (frames[k0 + 1:], frames[:k0][::-1]):
        prev = a
        for c in side:
            m = vis[:, prev] & vis[:, c]
            if m.sum() < 12:
                continue
            Hm, _ = cv2.findHomography(tracks[m, prev], tracks[m, c], cv2.RANSAC, 2.0)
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
    vis0, vis = vis, vis.copy()
    for _ in range(2):
        Rs, Ts, Xs, f, _ = _adjust(tracks, vis, Rs, Ts, Xs, f, W, H, a, solve_focal, nodal=True, prior=prior, tol=1e-4)
        _select_inliers(tracks, vis0, vis, Rs, Ts, Xs, f, W, H, outlier_px, nodal=True)
    score = robust_score(tracks, vis0, Rs, Ts, Xs, f, W, H, nodal=True)
    if log:
        log(f'    nodal f={f:8.1f}px  frames {len(Rs)}/{len(frames)}  score {score:.3f}px')
    return dict(R=Rs, T=Ts, X=Xs, f=f, score=score, n_frames=len(Rs), vis=vis)


# ---------------------------------------------------------------------------------- public entry point

START_FOVS = (55.0, 35.0, 85.0)      # focal unknown: solved from the first; the others only if that fails
MEASURED_BELOW = 0.02                # focal known to better than 2% from the tracks alone = 'measured'


def focal_of_lens(mm, sensor_width_mm, W):
    """Pixels from a lens in mm and the sensor's width in mm (at the frame's full width)."""
    return mm / sensor_width_mm * W


def solve_camera(tracks, W, H, focal=None, focal_prior=None, mode='auto', nodal_px=1.5, n_keyframes=30,
                 outlier_px=3.0, log=print):
    """Solve a camera from point tracks (N, F, 2), nan where a track is not visible.

    focal: pixels if known (then held fixed; see focal_of_lens), else solved along with everything else.
    focal_prior: optional (focal px, sigma of log focal), a soft hint for shots that barely pin the focal
    down (focal.vanishing_focal gives one from straight lines). Good tracks override it.
    mode: 'auto' (tripod if no keyframe pair shows parallax > nodal_px), 'free' or 'nodal'.
    Returns dict with R_wc (F,3,3), t_wc (F,3) (nan for frames it could not register), K (3,3), focal,
    focal_sigma_pct (one standard error, None if given), focal_source ('given', 'measured' or, when the
    tracks alone leave it looser than 2%, 'inferred'), points (N,3) (nan where not triangulated; unit
    directions for a tripod solve), per-frame median reprojection px, rms_px, mode, keyframes, the init
    pair and its parallax."""
    log = log or (lambda *a: None)
    tracks = np.asarray(tracks, np.float64)
    N, F = tracks.shape[:2]
    vis_all = _visible(tracks)
    ks = _keyframes(vis_all, n_keyframes)
    best, _ = _best_pair(tracks, vis_all, ks)
    par = best[3] if best else 0.0
    if mode == 'auto':
        mode = 'free' if (best is not None and par > nodal_px) else 'nodal'
    log(f'camera solve: {N} tracks x {F} frames, {len(ks)} keyframes, best pair parallax {par:.2f}px -> {mode}')
    nodal = mode == 'nodal'
    if not nodal and best is None:
        raise RuntimeError('camera solve failed: no two keyframes share enough tracks')
    solve_focal = focal is None

    # 1-2: the keyframe reconstruction. The focal length is free from the first adjustment on
    def recon(f0):
        try:
            kw = dict(solve_focal=solve_focal, log=log, outlier_px=outlier_px, prior=focal_prior)
            r = (_reconstruct_nodal(tracks, vis_all, ks, f0, W, H, **kw) if nodal else
                 _reconstruct(tracks, vis_all, ks, (best[1], best[2]), f0, W, H, **kw))
        except (cv2.error, np.linalg.LinAlgError, ValueError):
            return None
        return r if r is not None and r['n_frames'] >= max(3, len(ks) // 2) else None

    starts = ([focal] if not solve_focal else ([focal_prior[0]] if focal_prior else []) +
              [focal_of_fov(v, W) for v in START_FOVS])
    rec = None
    for f0 in starts:
        r = recon(f0)
        if r is not None and (rec is None or (r['n_frames'], -r['score']) > (rec['n_frames'], -rec['score'])):
            rec = r
        if rec is not None and rec['n_frames'] == len(ks) and rec['score'] < 1.0:
            break
    if rec is None:
        raise RuntimeError('camera solve failed: no reconstruction')
    Rs, Ts, Xs, f, vis = rec['R'], rec['T'], rec['X'], rec['f'], rec['vis']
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
    # full bundle adjustment, choosing the inliers again until next to none change side
    _select_inliers(tracks, vis_all, vis, Rs, Ts, Xs, f, W, H, outlier_px, nodal)
    for _ in range(4):
        Rs, Ts, Xs, f, sigma = _adjust(tracks, vis, Rs, Ts, Xs, f, W, H, fix, solve_focal, nodal=nodal, prior=focal_prior)
        if _select_inliers(tracks, vis_all, vis, Rs, Ts, Xs, f, W, H, outlier_px, nodal) <= 1e-4 * vis.sum():
            break
    source = 'given' if not solve_focal else 'measured' if sigma <= MEASURED_BELOW else 'inferred'
    if solve_focal and focal_prior:
        sigma = 1.0 / math.hypot(1.0 / max(sigma, 1e-9), 1.0 / focal_prior[1])

    R_wc = np.full((F, 3, 3), np.nan)
    t_wc = np.full((F, 3), np.nan)
    for c in Rs:
        R_wc[c], t_wc[c] = Rs[c], Ts[c]
    pts = np.full((N, 3), np.nan)
    for p, X in Xs.items():
        pts[p] = X
    ep, ec, ev = _obs_errors(tracks, vis, Rs, Ts, Xs, f, W, H, nodal)
    per_frame = np.array([np.median(ev[ec == c]) if (ec == c).any() else np.nan for c in range(F)])
    seen = _obs_errors(tracks, vis_all, Rs, Ts, Xs, f, W, H, nodal)[2]
    dropped = len(seen) - len(ev)
    out = dict(R_wc=R_wc, t_wc=t_wc, K=K_of(f, W, H), focal=f, W=W, H=H, points=pts, mode=mode,
               focal_sigma_pct=None if sigma is None else 100.0 * sigma, focal_source=source,
               per_frame_px=per_frame, rms_px=float(np.sqrt(np.mean(ev ** 2))) if len(ev) else None,
               median_px=float(np.median(ev)) if len(ev) else None, n_registered=len(Rs), n_points=len(Xs),
               dropped_obs=dropped, keyframes=ks, init_pair=None if nodal else [int(best[1]), int(best[2])],
               parallax_px=par)
    log(f'camera solve done: {mode}, f={f:.1f}px ({source}' + (f', +-{100 * sigma:.2f}%' if sigma else '') +
        f'), {len(Rs)}/{F} frames, {len(Xs)} points, median {out["median_px"]:.3f}px, rms {out["rms_px"]:.3f}px, '
        f'{dropped} outlier observations')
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
