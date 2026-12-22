"""Camera tracking without an object mesh (P21): structure from motion on point tracks.

This is the method match-move tools use, and recent learned systems (MegaSaM, VGGT-based SLAM) still
finish with a bundle adjustment of this kind:
  1. Keyframes. Pick pairs with enough parallax, i.e. a homography explains the pair badly, and start
     from every pose such a pair allows (a flat wall or a long lens allows several).
  2. Add the other keyframes one at a time, nearest first. Use PnP + RANSAC on points already in 3D,
     then triangulate the new points they see. Bundle-adjust as you go.
  3. Register every remaining frame against the keyframe scene, triangulate the rest, then
     bundle-adjust all cameras, all points and the focal length together with a robust loss.
     Drop outlier observations and solve once more.
An unknown focal length is solved with everything else, from an ordinary starting lens, in every bundle
adjustment. The result says how tightly the tracks pin it (focal_sigma_pct).
If turning alone explains nearly every track, the camera only turns (tripod / nodal pan). The solve is
then rotations + focal, with points at infinity (directions).

The lens may bend the picture (camtrack.lens): two radial terms are solved along with the focal length,
and dropped again if the tracks show no need for them. Leaving a real bend out does not show up as a bad
reprojection error. The focal length silently absorbs it and comes out 15-50% wrong.

Conventions: OpenCV world->camera (x_c = R X + t), square pixels, principal point at the image centre
(pixel centres at integers, as in motiontrack.camera). Tracks are (N, F, 2) pixels, nan = not visible.
"""
import math
import numpy as np
import cv2
from scipy.linalg import cho_factor, cho_solve
from scipy.optimize import least_squares
from scipy.sparse import csr_matrix

from .lens import Lens


# ---------------------------------------------------------------------------------- small helpers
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
MIN_SCALE = 0.1        # px: the robust loss never gets tighter than this
CHUNK = 192            # points eliminated together; each group only touches the cameras that see it


class _Problem:
    """One bundle adjustment's normal equations, points eliminated (Schur complement).

    The step is solved exactly. An iterative inner solver (scipy's lsmr, used here before) stalls in the
    focal/depth valley and stopped 19% off a focal length the tracks pin to better than 0.1%.
    Points are sorted by the frames they span and eliminated in groups, so each group's block is only
    as wide as its span: less work, and memory stays bounded on long shots."""

    def __init__(self, obs_c, obs_p, obs_uv, C, P, fix_cam, solve, nodal):
        self.C, self.P, self.nodal = C, P, nodal
        self.nc = 3 if nodal else 6
        self.shared = np.where(solve)[0]                        # which of (log f, k1, k2) are unknown
        self.nk = self.nc * (C - 1)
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
            wide = self.nc * (s1 - s0) + len(self.shared)
            at = (((self.op[use] - a)[:, None] * 3 + np.arange(3)) * wide)[:, :, None] + \
                (self.nc * (s - s0))[:, None, None] + np.arange(self.nc)
            self.groups.append((a, b, use, s0, s1))
            self.at.append(at)

    def project(self, R, T, X, lens):
        RX = (R[self.oc] @ X[self.op][:, :, None])[:, :, 0]
        Xc = RX if self.nodal else RX + T[self.oc]
        z = np.where(np.abs(Xc[:, 2]) < 1e-9, 1e-9, Xc[:, 2])
        x = Xc[:, :2] / z[:, None]
        q = np.sum(x * x, axis=1)
        off = lens.f * x * (1 + q * (lens.k1 + lens.k2 * q))[:, None]
        return RX, z, x, q, off, off + lens.centre - self.uv

    def build(self, R, T, X, lens, w, bow=None):
        """Weighted normal equations. w: the loss's slope per observation; bow: how fast that slope falls
        along the residual (second-order term, Triggs), so the step is near-Newton. Unknowns: a left rotation update and a translation per free
        camera, the points, and the shared lens values (log focal, k1, k2)."""
        nc, nk, ns = self.nc, self.nk, len(self.shared)
        n, G = len(self.oc), nk + ns
        f, k1, k2 = lens.f, lens.k1, lens.k2
        RX, z, x, q, off, r = self.project(R, T, X, lens)
        bend = 1 + q * (k1 + k2 * q)
        Dx = f * (2 * k1 + 4 * k2 * q)[:, None, None] * x[:, :, None] * x[:, None, :]     # d(pixel)/d(x, y)
        Dx[:, 0, 0] += f * bend
        Dx[:, 1, 1] += f * bend
        dp = np.empty((n, 2, 3))                                 # d(pixel)/d(camera-space point)
        dp[:, :, :2] = Dx / z[:, None, None]
        dp[:, :, 2] = -np.sum(Dx * x[:, None, :], axis=2) / z[:, None]
        A = np.empty((n, 2, nc))                                 # d(exp(w) R X)/dw = -[R X]x
        A[:, :, 0] = dp[:, :, 2] * RX[:, 1:2] - dp[:, :, 1] * RX[:, 2:3]
        A[:, :, 1] = dp[:, :, 0] * RX[:, 2:3] - dp[:, :, 2] * RX[:, 0:1]
        A[:, :, 2] = dp[:, :, 1] * RX[:, 0:1] - dp[:, :, 0] * RX[:, 1:2]
        if not self.nodal:
            A[:, :, 3:] = dp
        B = dp @ R[self.oc]
        S = np.stack([off, f * x * q[:, None], f * x * (q * q)[:, None]], 2)[:, :, self.shared]

        def weighted(J):
            out = J * w[:, None, None]
            if bow is not None:
                out -= (bow[:, None] * r)[:, :, None] * (r[:, None, :] @ J)
            return out.transpose(0, 2, 1)

        wAt, wBt, wSt = weighted(A), weighted(B), weighted(S)
        wr = (r * w[:, None])[:, None, :]
        AtA = (self.sum_c @ (wAt @ A).reshape(n, -1)).reshape(-1, nc, nc)
        AtS = (self.sum_c @ (wAt @ S).reshape(n, nc * ns)).reshape(nk, ns)
        H, g = np.zeros((G, G)), np.zeros(G)
        for c in range(self.C - 1):
            i = slice(nc * c, nc * c + nc)
            H[i, i] = AtA[c]
        H[:nk, nk:], H[nk:, :nk] = AtS, AtS.T
        H[nk:, nk:] = (wSt @ S).sum(0)
        g[:nk] = (self.sum_c @ (wr @ A)[:, 0]).ravel()
        g[nk:] = (wr @ S)[:, 0].sum(0)
        V = (self.sum_p @ (wBt @ B).reshape(n, -1)).reshape(-1, 3, 3)
        b = self.sum_p @ (wr @ B)[:, 0]
        BtS = (self.sum_p @ (wBt @ S).reshape(n, 3 * ns)).reshape(self.P, 3, ns)
        if self.nodal:                                           # directions are scale-free: hold length at 1
            ln = np.linalg.norm(X, axis=1, keepdims=True)
            u = X / ln
            V = V + u[:, :, None] * u[:, None, :]
            b = b + u * (ln - 1.0)
        BtA = wBt @ A
        E = []
        for (a, b_, use, s0, s1), at in zip(self.groups, self.at):
            span = nc * (s1 - s0)
            e = np.zeros((b_ - a, 3, span + ns))
            e.ravel()[at] = BtA[use]
            e[:, :, span:] = BtS[a:b_]
            E.append(e)
        self.H, self.g, self.V, self.b, self.E = H, g, V, b, E
        self.parts = (A, S, r, w)

    def add_prior(self, off, weight):
        """Soft hints on the shared values: their distance from the hint, and the weight, per value."""
        i = self.nk + np.arange(len(self.shared))
        self.H[i, i] += weight
        self.g[i] += weight * off

    def _cols(self, s0, s1):
        return np.r_[np.arange(self.nc * s0, self.nc * s1), np.arange(self.nk, len(self.g))]

    def reduce(self, lam):
        """Reduced camera + lens system (S, rhs gradient) with damping lam, and V^-1."""
        eye = np.eye(3)
        Vd = self.V + (lam * np.einsum('pii->pi', self.V) + 1e-12)[:, :, None] * eye
        Vi = np.linalg.inv(Vd)
        S, gr, nk = self.H.copy(), self.g.copy(), self.nk
        S[np.diag_indices(len(S))] += lam * np.diag(self.H) + 1e-12
        for (a, b_, _, s0, s1), e in zip(self.groups, self.E):
            Y = Vi[a:b_] @ e
            k = e.shape[2]
            M = e.reshape(-1, k).T @ Y.reshape(-1, k)
            q = Y.reshape(-1, k).T @ self.b[a:b_].ravel()
            i, j, m = self.nc * s0, self.nc * s1, self.nc * (s1 - s0)
            S[i:j, i:j] -= M[:m, :m]
            S[i:j, nk:] -= M[:m, m:]
            S[nk:, i:j] -= M[m:, :m]
            S[nk:, nk:] -= M[m:, m:]
            gr[i:j] -= q[:m]
            gr[nk:] -= q[m:]
        return S, gr, Vi

    def step(self, lam):
        S, gr, Vi = self.reduce(lam)
        d = -cho_solve(cho_factor(S, lower=True, check_finite=False), gr, check_finite=False)
        rhs = self.b.copy()
        for (a, b_, _, s0, s1), e in zip(self.groups, self.E):
            rhs[a:b_] += e @ d[self._cols(s0, s1)]
        return d, -np.einsum('pij,pj->pi', Vi, rhs)

    def shared_sigma(self):
        """Standard error of log focal, k1 and k2 (nan where held) from how much each track pulls on them
        (cluster-robust "sandwich" estimate, one cluster per track). Errors along one track are not
        independent: a drifting track is wrong the same way for many frames, and counting its frames
        separately makes the plain covariance several times too confident."""
        S, _, Vi = self.reduce(1e-10)
        sc = 1.0 / np.sqrt(np.maximum(np.diag(S), 1e-30))
        e = np.zeros((len(S), len(self.shared)))
        e[self.nk + np.arange(len(self.shared)), np.arange(len(self.shared))] = 1.0
        v = sc[:, None] * np.linalg.lstsq(S * sc[:, None] * sc[None], sc[:, None] * e, rcond=1e-12)[0]
        A, Sd, r, w = self.parts
        out = np.full(3, np.nan)
        for j, which in enumerate(self.shared):
            vj = v[:, j]
            vc = vj[:self.nk].reshape(-1, self.nc)[self.os] * (~self.held)[:, None]
            move = np.einsum('nki,ni->nk', A, vc) + Sd @ vj[self.nk:]
            pull = self.sum_p @ (w * np.einsum('nk,nk->n', move, r))
            Ev = np.zeros((self.P, 3))
            for (a, b_, _, s0, s1), g_ in zip(self.groups, self.E):
                Ev[a:b_] = g_ @ vj[self._cols(s0, s1)]
            pull = pull - np.einsum('pi,pij,pj->p', self.b, Vi, Ev)
            out[which] = float(np.sqrt(np.sum(pull ** 2)))
        return out


def bundle_adjust(R, T, X, lens, obs_c, obs_p, obs_uv, fix_cam=0, solve=(True, False, False), nodal=False,
                  f_scale=1.0, max_iter=50, tol=1e-6, prior=None, fine=False):
    """Robust (Cauchy, f_scale px) bundle adjustment of cameras, points and lens by Levenberg-Marquardt
    with an exact step.
    R (C,3,3), T (C,3) world->camera (T ignored when nodal), X (P,3) points (directions when nodal), lens
    a Lens. Observations: camera index, point index, pixel (n,2) as filmed. Camera `fix_cam` is held (gauge).
    fine: for the final solve, tighten the loss below f_scale to what the measured noise calls for (2.4
    sigma, the usual tuning). Tracks from sharp video are good to 0.05 px, and there a track that has drifted
    by half a pixel must not count like a good one. From a rough start this only slows things down.
    solve: which of focal, k1, k2 are unknown. prior: optional soft hints for (log f, k1, k2), as (means
    (3,), sigmas (3,)) with an infinite sigma for no hint, weighed against the measured noise.
    Returns dict(R, T, X, lens, err (per observation, px), sigma (of log f, k1, k2, from the tracks alone; nan
    where held), scale (of the final robust loss, px), noise (variance, px^2), iters)."""
    pr = _Problem(obs_c, obs_p, obs_uv, len(R), len(X), fix_cam, solve, nodal)
    R, T, X = np.array(R, float), np.array(T, float), np.array(X, float)[pr.order]
    mean, inv2 = np.zeros(3), np.zeros(3)
    if prior is not None:
        mean, inv2 = np.asarray(prior[0], float), 1.0 / np.asarray(prior[1], float) ** 2
    mean, inv2 = mean[pr.shared], inv2[pr.shared]

    def off_hint(ln):
        return np.array([math.log(ln.f), ln.k1, ln.k2])[pr.shared] - mean

    def moved(ln, d):
        full = np.zeros(3)
        full[pr.shared] = d
        return ln.with_(f=ln.f * math.exp(min(0.3, max(-0.3, full[0]))), k1=ln.k1 + full[1], k2=ln.k2 + full[2])

    def sq(R_, T_, X_, ln):
        return np.sum(pr.project(R_, T_, X_, ln)[5] ** 2, axis=1)

    def cost(e2_, X_, ln, s, noise):
        c = float((s * s * np.log1p(e2_ / (s * s))).sum())
        if nodal:
            c += float(((np.linalg.norm(X_, axis=1) - 1.0) ** 2).sum())
        return c + float((noise * inv2 * off_hint(ln) ** 2).sum())

    e2 = sq(R, T, X, lens)
    iters = 0
    # graduated robustness: a wide loss first (from a bad start every residual sits in the flat part of
    # a tight robust loss), down to f_scale px
    floor = lambda: min(f_scale, max(MIN_SCALE, 2.4 * math.sqrt(np.median(e2) / 1.386))) if fine else f_scale
    s = max(floor(), 2.0 * math.sqrt(np.median(e2)))
    while True:
        noise = max(float(np.median(e2)) / 1.386, 1e-4)         # variance: a Rayleigh median is 1.177 sigma
        last = s <= floor() * 1.05
        lam, c0 = 1e-4, cost(e2, X, lens, s, noise)
        for _ in range(max_iter):
            w = 1.0 / (1.0 + e2 / (s * s))
            pr.build(R, T, X, lens, w, np.minimum(2.0 * w * w / (s * s), 0.9 * w / np.maximum(e2, 1e-12)))
            pr.add_prior(off_hint(lens), noise * inv2)
            iters += 1
            gain = 0.0
            for _try in range(10):
                try:
                    d, dx = pr.step(lam)
                except np.linalg.LinAlgError:
                    lam = max(lam * 10.0, 1e-8)
                    continue
                cd = d[:pr.nk].reshape(-1, pr.nc)
                R1, T1 = R.copy(), T.copy()
                R1[pr.free] = rotmats(cd[:, :3]) @ R[pr.free]
                if not nodal:
                    T1[pr.free] += cd[:, 3:]
                X1, lens1 = X + dx, moved(lens, d[pr.nk:])
                e21 = sq(R1, T1, X1, lens1)
                c1 = cost(e21, X1, lens1, s, noise)
                if np.isfinite(c1) and c1 < c0:
                    gain = (c0 - c1) / c0
                    R, T, X, lens, e2, c0 = R1, T1, X1, lens1, e21, c1
                    lam = max(lam / 10.0, 1e-10)
                    break
                lam = max(lam * 10.0, 1e-8)
            if gain < (tol if last else 1e-3):                  # the wide stages only need to get close
                break
        if last:
            break
        s = max(floor(), min(s / 3.0, 2.0 * math.sqrt(np.median(e2))))
    sig = np.full(3, np.nan)
    if len(pr.shared):
        pr.build(R, T, X, lens, 1.0 / (1.0 + e2 / (s * s)))
        sig = pr.shared_sigma()
    X_out = np.empty_like(X)
    X_out[pr.order] = X
    noise = max(float(np.median(e2)) / 1.386, 1e-4)
    return dict(R=R, T=T, X=X_out, lens=lens, err=np.sqrt(e2)[pr.back], sigma=sig, scale=s, noise=noise, iters=iters)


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


def _spread(tracks, vis, frames, per_frame, cells=(12, 7)):
    """Indices of a small set of tracks that still ties every frame to the others and covers the picture: per
    frame the longest track of each cell of a grid, then the second longest, ... (the longest ones overall
    can all sit on one flat strip of the scene, which says nothing about depth or lens). Past LONG frames all are
    alike and chance decides: someone walking along with the camera has the longest tracks of all."""
    length, keep = vis[:, frames].sum(1), np.zeros(len(vis), bool)
    seen = length
    length = np.minimum(length, LONG) + np.random.default_rng(0).random(len(length))
    lo, hi = np.nanmin(tracks[:, frames], (0, 1)), np.nanmax(tracks[:, frames], (0, 1))
    for c in frames:
        ids = np.nonzero(vis[:, c] & (seen >= 2))[0]
        g = np.minimum((tracks[ids, c] - lo) / np.maximum(hi - lo, 1e-9) * cells, np.array(cells) - 1).astype(int)
        cell = g[:, 0] * cells[1] + g[:, 1]
        order = np.lexsort((-length[ids], cell))
        first = np.searchsorted(cell[order], cell[order])        # rank of each track inside its cell
        rank = np.empty(len(ids), int)
        rank[order] = np.arange(len(ids)) - first
        keep[ids[np.lexsort((-length[ids], rank))[:per_frame]]] = True
    return np.nonzero(keep)[0]


def _parallax(tracks, vis, a, b, cap=40.0):
    """Mean homography residual (px, at most `cap` per track) of the tracks shared by frames a and b:
    how badly a pure rotation explains the pair (about the noise for a tripod camera), and how many tracks they share.
    Not the median: with most tracks on one flat wall that is 0 however far the camera moved."""
    m = vis[:, a] & vis[:, b]
    n = int(m.sum())
    if n < 30:
        return 0.0, n
    p, q = tracks[m, a].astype(np.float64), tracks[m, b].astype(np.float64)
    Hm, _ = cv2.findHomography(p, q, cv2.RANSAC, 2.0, maxIters=300)
    if Hm is None:
        return 0.0, n
    r = np.linalg.norm(cv2.perspectiveTransform(p[None], Hm)[0] - q, axis=1)
    return float(np.mean(np.minimum(r, cap))), n


def _best_pairs(tracks, vis, ks, most=4):
    """The best starting pairs, best first: (score, a, b, parallax, shared tracks). Each from another part of the shot or
    of another width: where someone walks through the picture no start may work, and a second later every one does."""
    info = []
    for ia, a in enumerate(ks):
        for b in ks[ia + 1:]:
            par, n = _parallax(tracks, vis, a, b)
            if n >= 40:
                info.append((par * math.sqrt(n), a, b, par, n))
    out, apart = [], (ks[-1] - ks[0]) / 6
    for q in sorted(info, reverse=True):
        if len(out) < most and all(abs(q[1] - o[1]) + abs(q[2] - o[2]) > apart for o in out):
            out.append(q)
    return out


# ---------------------------------------------------------------------------------- free-moving camera
def _flat(tracks, vis, lens):
    """The visible observations as a perfect lens would have seen them."""
    if lens.perfect:
        return tracks
    out = np.full_like(tracks, np.nan)
    out[vis] = lens.undistort(tracks[vis])
    return out


def _pair_poses(p, q, K):
    """Every pose of frame b (frame a at the origin) worth starting from, best first: [(R, t, tracks that fit)].

    Two frames often allow more than one answer. Tracks on one flat wall fit two (the homography's), and a long lens
    sees a scene and its mirror image in depth, the camera turning the other way, almost alike. Which one is right only
    shows once more frames join, so each gets its try."""
    f, Ki = K[0, 0], np.linalg.inv(K)
    x, y = np.c_[p, np.ones(len(p))] @ Ki.T, np.c_[q, np.ones(len(q))] @ Ki.T
    turns = []
    E, inl = cv2.findEssentialMat(p, q, K, method=cv2.RANSAC, prob=0.9999, threshold=1.0)
    if E is not None and E.shape == (3, 3):
        turns.append(cv2.recoverPose(E, p, q, K, mask=inl.copy())[1])
    Hm, on = cv2.findHomography(p, q, cv2.RANSAC, 2.0)
    if Hm is not None:
        for R, n in zip(*(cv2.decomposeHomographyMat(Hm, K)[i] for i in (1, 3))):
            if np.mean((x[on.ravel() > 0] @ n.ravel()) > 0) > 0.5:         # the wall is in front of the camera
                turns.append(R)
    flip = np.diag([1.0, 1.0, -1.0])
    turns += [flip @ R @ flip for R in turns]

    def off(R, t):                                                         # signed distance to the epipolar line, px
        l = np.cross(t, x @ R.T)
        m = np.cross(y, t) @ R
        return f * np.sum(y * l, 1) / np.sqrt(l[:, 0] ** 2 + l[:, 1] ** 2 + m[:, 0] ** 2 + m[:, 1] ** 2 + 1e-18)

    out = []
    for R in turns:
        w = np.ones(len(x))
        for _ in range(15):                                                # the direction of travel for this turn
            A = np.cross(x @ R.T, y)
            t = np.linalg.svd(A * w[:, None], full_matrices=False)[2][-1]
            w = 1.0 / (1.0 + off(R, t) ** 2) / np.maximum(np.linalg.norm(A, axis=1), 1e-9) ** 0.5
        base = np.linalg.svd(t[None])[2][1:]                               # two directions across t
        pose = lambda v: (cv2.Rodrigues(v[:3])[0] @ R, t + v[3:] @ base)
        v = least_squares(lambda v: off(*pose(v)), np.zeros(5), loss='cauchy', max_nfev=30).x
        R1, t1 = pose(v)
        t1 = t1 / np.linalg.norm(t1)
        e = off(R1, t1)
        fit = np.abs(e) < 1.0
        depth = lambda t_: _depths(x, y, R1, t_)
        z0, z1 = depth(t1)
        if np.sum(fit & (z0 > 0) & (z1 > 0)) < np.sum(fit & (z0 < 0) & (z1 < 0)):
            t1, (z0, z1) = -t1, (-z0, -z1)
        fit &= (z0 > 0) & (z1 > 0)
        cost = float(np.sum(np.where((z0 > 0) & (z1 > 0), np.minimum(e ** 2, 4.0), 4.0)))
        if all(np.linalg.norm(rvec(R1 @ o[1].T)) > 0.004 or np.abs(t1 @ o[2]) < 0.995 for o in out):
            out.append((cost, R1, t1, fit))
    out = sorted((o for o in out if o[3].sum() >= 20), key=lambda o: o[0])
    return [o[1:] for o in out[:4] if o[0] < 1.5 * out[0][0] + 0.1 * len(p)]


def _depths(x, y, R, t):
    """Depth of each point in both frames, from its two rays (least squares)."""
    u = x @ R.T                                                            # z1 * y = z0 * u + t
    uu, yy, uy, ut, yt = (u * u).sum(1), (y * y).sum(1), (u * y).sum(1), u @ t, y @ t
    d = uu * yy - uy ** 2
    d = np.where(np.abs(d) < 1e-15, 1e-15, d)
    return (uy * yt - yy * ut) / d, (uu * yt - uy * ut) / d


def _reconstruct(tracks, vis, frames, pair, lens, solve, prior=None, log=None, outlier_px=3.0):
    """Incremental reconstruction over `frames` (sorted indices), starting from `pair`, from each pose it allows. The
    best of them (see _grow)."""
    flat = _flat(tracks, vis, lens)
    a, b = pair
    ids = np.where(vis[:, a] & vis[:, b])[0]
    got = None
    for R, t, fit in _pair_poses(flat[ids, a], flat[ids, b], lens.K):
        try:
            r = _grow(tracks, vis, frames, pair, (R, t, ids[fit]), lens, solve, prior, log, outlier_px)
        except (cv2.error, np.linalg.LinAlgError):
            continue
        if r is not None and (got is None or _better(r, got)):
            got = r
    return got


def _grow(tracks, vis, frames, pair, start, lens, solve, prior=None, log=None, outlier_px=3.0):
    """The reconstruction from one starting pose of the pair, a keyframe at a time. Inliers are
    chosen again after every bundle adjustment. Returns dict(R, T, X {pt: xyz}, lens, score, median,
    n_frames, vis (observations kept)) or None."""
    vis0, vis = vis, vis.copy()
    flat = _flat(tracks, vis0, lens)
    a, b = pair
    Rs, Ts = {a: np.eye(3), b: start[0]}, {a: np.zeros(3), b: start[1]}
    Xs = _triangulate(flat, vis, Rs, Ts, lens.K, [a, b], start[2], min_angle_deg=0.5)
    if len(Xs) < 60:                             # a distant wall: hardly any depth yet, but it holds the camera's turn
        Xs = _triangulate(flat, vis, Rs, Ts, lens.K, [a, b], start[2], min_angle_deg=0.03)
    if len(Xs) < 20:
        return None
    reg = [a, b]
    todo = [c for c in frames if c not in reg]
    added = 0
    while todo:
        # next frame: the unregistered one sharing most triangulated points
        have = vis[sorted(Xs)]
        c = max(todo, key=lambda c_: (int(have[:, c_].sum()), c_))
        if have[:, c].sum() < 12:
            break
        near = min(reg, key=lambda r_: abs(r_ - c))
        res = _register(flat, vis, Xs, c, lens.K, guess=(Rs[near], Ts[near]))
        todo.remove(c)
        if res is None:
            continue
        Rs[c], Ts[c] = res[0], res[1]
        reg.append(c)
        added += 1
        new = [i for i in np.where(vis[:, c])[0].tolist() if i not in Xs]
        Xs.update(_triangulate(flat, vis, Rs, Ts, lens.K, sorted(reg), new))
        if added % 4 == 0 or not todo:
            r = _adjust(tracks, vis, Rs, Ts, Xs, lens, a, solve, prior=prior, tol=1e-4)
            Rs, Ts, Xs, lens = r['R'], r['T'], r['X'], r['lens']
            _select_inliers(tracks, vis0, vis, Rs, Ts, Xs, lens, outlier_px)
            flat = _flat(tracks, vis0, lens)
    return _keyframe_result(tracks, vis0, vis, Rs, Ts, Xs, lens, False, frames, log)


def _slide_lens(tracks, vis0, frames, rec, f, solve, prior, log, outlier_px, straight=False):
    """The reconstruction `rec` carried over to focal length f, then solved: first with f held, then free.
    A longer lens from further back gives nearly the same picture, which is what traps a solve started at the
    wrong lens. Moving every camera back in proportion goes along that valley instead of climbing out of it."""
    s = f / rec['lens'].f
    Rs, Ts, Xs, lens, vis = dict(rec['R']), {}, dict(rec['X']), rec['lens'].with_(f=f), rec['vis'].copy()
    if straight:                                                 # and without the bend it had
        lens, solve = lens.with_(k1=0.0, k2=0.0), (solve[0], False, False)
    P = np.array(list(Xs.values()))
    for c, T in rec['T'].items():
        Ts[c] = T + np.array([0.0, 0.0, (s - 1.0) * float(np.median(P @ Rs[c][2] + T[2]))])
    a, score = min(Rs), None
    try:
        for mask in ((False, *solve[1:]), solve, solve):
            r = _adjust(tracks, vis, Rs, Ts, Xs, lens, a, mask, prior=prior, tol=1e-4, max_iter=15)
            Rs, Ts, Xs, lens = r['R'], r['T'], r['X'], r['lens']
            flat = _flat(tracks, vis0, lens)
            for c in (c for c in frames if c not in Rs):
                near = min(Rs, key=lambda r_: abs(r_ - c))
                res = _register(flat, vis0, Xs, c, lens.K, guess=(Rs[near], Ts[near]))
                if res is not None:
                    Rs[c], Ts[c] = res[0], res[1]
            new = [i for i in np.nonzero(vis0[:, sorted(Rs)].sum(1) >= 2)[0].tolist() if i not in Xs]
            Xs.update(_triangulate(flat, vis0, Rs, Ts, lens.K, sorted(Rs), new))
            _select_inliers(tracks, vis0, vis, Rs, Ts, Xs, lens, outlier_px)
            now = _score(tracks, vis0, frames, Rs, Ts, Xs, lens)[0]
            if now > 1.1 * rec['score'] or (score is not None and now > 0.999 * score and mask == solve):
                break
            score = now
    except (cv2.error, np.linalg.LinAlgError):
        return None
    return _keyframe_result(tracks, vis0, vis, Rs, Ts, Xs, lens, False, frames, log)


def _far_errors(tracks, vis, Rs, Ts, Xs, lens):
    """Reprojection errors of the tracks that have no point in Xs, each with the best point these cameras allow for it,
    however far away and however loosely its depth is known."""
    cams = np.array(sorted(Rs))
    ids = np.array([i for i in np.nonzero(vis[:, cams].sum(1) >= 2)[0].tolist() if i not in Xs], int)
    if not len(ids):
        return np.zeros(0)
    R, T = np.array([Rs[c] for c in cams]), np.array([Ts[c] for c in cams])
    see = vis[np.ix_(ids, cams)]
    uv = np.where(see[..., None], tracks[np.ix_(ids, cams)], 0.0)
    ray = np.where(see[..., None], (lens.undistort(uv.reshape(-1, 2)).reshape(uv.shape) - lens.centre) / lens.f, 0.0)
    A = np.concatenate([ray[..., k:k + 1] * np.c_[R[:, 2], T[:, 2]][None] - np.c_[R[:, k], T[:, k]][None] for k in (0, 1)], 1)
    A *= np.tile(see, (1, 2))[..., None]
    near = np.linalg.svd(A)[2][:, -1]                                      # homogeneous: a point, or a direction
    far = np.linalg.svd(A[..., :3])[2][:, -1]
    best = np.full(see.shape, np.inf)
    for P in (near, np.c_[far, np.zeros(len(far))]):
        c = np.einsum('fij,nj->nfi', R, P[:, :3]) + P[:, None, 3:] * T[None]
        c *= np.where(np.sum(np.sign(c[..., 2]) * see, 1) < 0, -1.0, 1.0)[:, None, None]
        x = c[..., :2] / np.where(np.abs(c[..., 2]) < 1e-12, 1e-12, c[..., 2])[..., None]
        e = np.linalg.norm(lens.distort((lens.centre + lens.f * x).reshape(-1, 2)).reshape(x.shape) - uv, axis=2)
        e = np.where((c[..., 2] <= 0) | (np.linalg.norm(x, axis=2) > lens.r_max()), np.inf, e)
        cost = lambda q: np.sum(np.where(see, np.minimum(q, 2.0), 0.0) ** 2, 1)
        best = np.where((cost(e) < cost(best))[:, None], e, best)
    return best[see]


def _score(tracks, vis0, frames, Rs, Ts, Xs, lens, nodal=False):
    """(score, median error of the points, every error) of a keyframe solve. The score is over every observation, so what nothing
    explains counts as a miss. A track too far away to have a depth is no miss: under the right lens a distant wall
    has none, and a wrong lens that bends it into depth must not win for that."""
    e = _obs_errors(tracks, vis0, Rs, Ts, Xs, lens, nodal)[2]
    far = np.zeros(0) if nodal else _far_errors(tracks, vis0, Rs, Ts, Xs, lens)
    every = np.r_[e, far, np.full(max(0, int(vis0[:, frames].sum()) - len(e) - len(far)), np.inf)]
    return robust_score(every), float(np.median(e)) if len(e) else 1e9, every


def _better(a, b):
    """Does solve a explain the shot better than b? Errors count up to four times the tighter one's typical error: past
    that a track is simply not explained. With a wide limit, people walking through the shot drown the difference."""
    clip = _limit(a, b)
    return robust_score(a['every'], clip) < robust_score(b['every'], clip)


def _clean(r):
    """Does the solve explain nearly every observation, down to the noise of the tracks?"""
    return r['median'] < 1.0 and float(np.mean(r['every'] < 4.0 * r['median'])) > 0.85


def _limit(*recs):
    return float(np.clip(4.0 * min(r['median'] for r in recs), 0.4, 2.0))


def _keyframe_result(tracks, vis0, vis, Rs, Ts, Xs, lens, nodal, frames, log):
    score, med, every = _score(tracks, vis0, frames, Rs, Ts, Xs, lens, nodal)
    if log:
        log(f'    {"tripod" if nodal else "moving"}: f={lens.f:.1f}px k=({lens.k1:+.4f}, {lens.k2:+.4f})  '
            f'frames {len(Rs)}/{len(frames)}  points {len(Xs)}  median {med:.3f}px  score {score:.3f}px')
    return dict(R=Rs, T=Ts, X=Xs, lens=lens, score=score, median=med, n_frames=len(Rs), vis=vis, nodal=nodal, every=every)


def _adjust(tracks, vis, Rs, Ts, Xs, lens, fix, solve, nodal=False, prior=None, **kw):
    """Bundle-adjust the registered frames and points (dicts by frame / track): bundle_adjust's result
    with R, T, X as such dicts again."""
    cams, pts = np.array(sorted(Rs)), np.array(sorted(Xs))
    pi, ci = np.nonzero(vis[np.ix_(pts, cams)])
    if len(np.unique(pi)) < len(pts):                            # a point nobody sees any more
        pts = pts[np.unique(pi)]
        pi, ci = np.nonzero(vis[np.ix_(pts, cams)])
    r = bundle_adjust([Rs[c] for c in cams], [Ts[c] for c in cams], [Xs[p] for p in pts], lens, ci, pi,
                      tracks[pts[pi], cams[ci]], fix_cam=int(np.searchsorted(cams, fix)), solve=solve,
                      nodal=nodal, prior=prior, **kw)
    r['R'] = {c: r['R'][k] for k, c in enumerate(cams.tolist())}
    r['T'] = {c: r['T'][k] for k, c in enumerate(cams.tolist())}
    r['X'] = {p: r['X'][k] for k, p in enumerate(pts.tolist())}
    return r


def _obs_errors(tracks, vis, Rs, Ts, Xs, lens, nodal=False):
    """Reprojection error of every visible observation of the points in Xs over the registered frames.
    Returns (track index, frame, px) arrays; a point behind the camera, or past the edge of what the
    lens model covers, counts as 1e9 px."""
    if not Xs or not Rs:
        return np.zeros(0, int), np.zeros(0, int), np.zeros(0)
    cams, pts = np.array(sorted(Rs)), np.array(sorted(Xs))
    R = np.array([Rs[c] for c in cams])
    T = np.zeros((len(cams), 3)) if nodal else np.array([Ts[c] for c in cams])
    X = np.array([Xs[p] for p in pts])
    pi, ci = np.nonzero(vis[np.ix_(pts, cams)])
    Xc = (R[ci] @ X[pi][:, :, None])[:, :, 0] + T[ci]
    z = Xc[:, 2]
    x = Xc[:, :2] / np.where(np.abs(z) < 1e-12, 1e-12, z)[:, None]
    e = np.linalg.norm(lens.distort(lens.centre + lens.f * x) - tracks[pts[pi], cams[ci]], axis=1)
    e[(z <= 0) | (np.linalg.norm(x, axis=1) > lens.r_max())] = 1e9
    return pts[pi], cams[ci], e


def _select_inliers(tracks, vis_all, vis, Rs, Ts, Xs, lens, px, nodal=False):
    """Decide the inliers again from ALL observations, as the solve now stands: drop those more than `px`
    off, and take back the ones that fit after all (an observation judged while the lens was still wrong
    deserves a second look). Points left with fewer than two observations go. Changes vis and Xs in
    place; returns how many observations changed side."""
    p, c, e = _obs_errors(tracks, vis_all, Rs, Ts, Xs, lens, nodal)
    ok = e <= px
    changed = int((vis[p, c] != ok).sum())
    vis[p, c] = ok
    cams = np.array(sorted(Rs))
    for q in [q for q in Xs if vis[q, cams].sum() < 2]:
        del Xs[q]
    return changed


def _weak_frames(tracks, vis_all, Rs, Ts, Xs, lens, px, nodal, fix, least=10):
    """Frames whose pose should not be trusted: fewer than `least` observations fit it, or most of the good
    points (those that fit in most of their frames) do not fit in this one."""
    p, c, e = _obs_errors(tracks, vis_all, Rs, Ts, Xs, lens, nodal)
    good = np.bincount(p, e <= px, len(tracks)) > 0.5 * np.bincount(p, minlength=len(tracks))
    c, e = c[good[p]], e[good[p]]
    n = max(Rs) + 1
    seen, fit = np.bincount(c, minlength=n), np.bincount(c[e <= px], minlength=n)
    return [k for k in Rs if k != fix and (fit[k] < least or fit[k] < 0.5 * seen[k])]


def robust_score(err, clip_px=2.0):
    """Truncated reprojection rms over every observation, outliers included (MSAC-style): a bad track
    counts, but at most clip_px per frame. Comparable between solves."""
    return float(np.sqrt(np.mean(np.minimum(err, clip_px) ** 2))) if len(err) else 1e9


# ---------------------------------------------------------------------------------- tripod camera
def _rot_from_h(Hm, Kf):
    M = np.linalg.inv(Kf) @ Hm @ Kf
    M /= np.cbrt(np.linalg.det(M))
    return _so3(M)


def _directions(flat, vis, Rs, lens, pts):
    """A unit direction per point, from the first registered frame that sees it."""
    Ki, out = np.linalg.inv(lens.K), {}
    cams = np.array(sorted(Rs))
    for p in pts:
        fs = cams[vis[p, cams]]
        if len(fs) >= 2:
            d = Rs[fs[0]].T @ (Ki @ np.r_[flat[p, fs[0]], 1.0])
            out[p] = d / np.linalg.norm(d)
    return out


def _register_nodal(flat, vis, Xs, c, lens, guess, near):
    """Rotation of frame c from the directions already solved: robust alignment of its rays to them. A
    homography from the neighbouring frame only starts it off. On a long lens that alone is several
    pixels out, enough to make every track in the frame look like an outlier."""
    ids = np.array([i for i in Xs if vis[i, c]], int)
    if len(ids) < 10:
        return None
    X = np.array([Xs[i] for i in ids])
    X = X / np.linalg.norm(X, axis=1, keepdims=True)
    ray = np.c_[(flat[ids, c] - lens.centre) / lens.f, np.ones(len(ids))]
    ray /= np.linalg.norm(ray, axis=1, keepdims=True)
    R = guess
    m = vis[:, near] & vis[:, c]
    if m.sum() >= 12:
        Hm, _ = cv2.findHomography(flat[m, near], flat[m, c], cv2.RANSAC, 2.0)
        if Hm is not None:
            R = _rot_from_h(Hm, lens.K) @ guess
    for _ in range(30):
        e = np.linalg.norm(ray - X @ R.T, axis=1) * lens.f
        s = max(1.0, 2.0 * float(np.median(e)))
        R1 = _so3((ray / (1 + (e / s) ** 2)[:, None]).T @ X)
        done = np.abs(R1 - R).max() < 1e-9
        R = R1
        if done:
            break
    return R


def _reconstruct_nodal(tracks, vis, frames, lens, solve, prior=None, log=None, outlier_px=3.0):
    flat = _flat(tracks, vis, lens)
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
            Hm, _ = cv2.findHomography(flat[m, prev], flat[m, c], cv2.RANSAC, 2.0)
            if Hm is None:
                continue
            Rs[c] = _rot_from_h(Hm, lens.K) @ Rs[prev]
            Ts[c] = np.zeros(3)
            prev = c
    if len(Rs) < 2:
        return None
    Xs = _directions(flat, vis, Rs, lens, range(len(tracks)))
    vis0, vis = vis, vis.copy()
    for _ in range(6):                                                    # until the inliers have settled
        if len(Xs) < 10:                                                   # nothing in this shot only turns
            return None
        r = _adjust(tracks, vis, Rs, Ts, Xs, lens, a, solve, nodal=True, prior=prior, tol=1e-4)
        Rs, Ts, Xs, lens = r['R'], r['T'], r['X'], r['lens']
        if _select_inliers(tracks, vis0, vis, Rs, Ts, Xs, lens, outlier_px, nodal=True) < 0.005 * vis0.sum():
            break
    return _keyframe_result(tracks, vis0, vis, Rs, Ts, Xs, lens, True, frames, log)


def _lens_terms(tracks, rec, solve, prior, log):
    """How many distortion terms the tracks really ask for: the fewest whose fit is not clearly worse
    (BIC, with the number of tracks as the sample size and a track's frames counted as one voice)."""
    fix = min(rec['R'])
    args = (tracks, rec['vis'], rec['R'], rec['T'], rec['X'])
    best = _adjust(*args, rec['lens'], fix, solve, nodal=rec['nodal'], prior=prior, tol=1e-5, fine=True)
    per_track = len(best['err']) / max(1, len(best['X']))
    s2 = best['scale'] ** 2
    cost = lambda r: float(np.sum(s2 * np.log1p(r['err'] ** 2 / s2)))
    for terms in (0, 1):
        ln = rec['lens'].with_(k1=rec['lens'].k1 if terms else 0.0, k2=0.0)
        mask = (solve[0], terms > 0, False)
        r = _adjust(*args, ln, fix, mask, nodal=rec['nodal'], prior=prior, tol=1e-5, fine=True, max_iter=40)
        worse = (cost(r) - cost(best)) / best['noise'] / per_track
        if log:
            log(f'    lens with {terms} distortion term(s): {worse:.1f} worse (allowed {(2 - terms) * math.log(len(best["X"])):.1f})')
        if worse < (2 - terms) * math.log(len(best['X'])):
            return mask, r
    return solve, best


# ---------------------------------------------------------------------------------- public entry point

START_FOVS = (55.0, 18.0, 35.0, 85.0)  # focal unknown: solved from the first two; the others only if those fail
LADDER_FOVS = (10.0, 20.0, 38.0, 70.0)       # then tried from that solution (see _slide_lens)
SEARCH_PER_FRAME = 90                # tracks per frame while choosing the lens,
POLISH_PER_FRAME = 40                # and in the first polish. The final solve uses them all
LONG = 6                             # keyframes: a track this long is long enough
SAME_LENS = 0.12                     # |log focal ratio| below this: the same answer
RIVAL = 1.01                         # another lens whose score is within 1% of the best cannot be ruled out
MEASURED_BELOW = 0.02                # focal known to better than 2% from the tracks alone = 'measured'
K_SIGMA = (0.3, 0.2)                 # soft hint that k1, k2 are small, so a few early frames can't run away


def focal_of_lens(mm, sensor_width_mm, W):
    """Pixels from a lens in mm and the sensor's width in mm (at the frame's full width)."""
    return mm / sensor_width_mm * W


def solve_camera(tracks, W, H, focal=None, focal_prior=None, distortion='auto', mode='auto',
                 n_keyframes=30, outlier_px=3.0, log=print):
    """Solve a camera from point tracks (N, F, 2), nan where a track is not visible.

    focal: pixels if known (then held fixed; see focal_of_lens), else solved along with everything else.
    focal_prior: optional (focal px, sigma of log focal), a soft hint for shots that barely pin the focal
    down (focal.vanishing_focal gives one from straight lines). Good tracks override it.
    distortion: 'auto' solves the lens's bend (k1, k2 of camtrack.lens) and keeps only the terms the
    tracks ask for; (k1, k2) holds a known one; None assumes a perfect lens (footage already undistorted).
    mode: 'auto' (tripod if turning alone explains the tracks as well as moving does), 'free' or 'nodal'.
    Returns dict with R_wc (F,3,3), t_wc (F,3) (nan for frames it could not place, or
    where too few tracks agree with the pose), lens (camtrack.lens.
    Lens), K (3,3), focal, focal_sigma_pct (one standard error, None if given), focal_source ('given',
    'measured' or, when the tracks alone leave it looser than 2%, 'inferred'), distortion (k1, k2),
    distortion_source ('given', 'measured', 'none needed' or 'assumed none'), points (N,3) (nan where not
    triangulated; unit directions for a tripod solve), follow (the share of all observations this
    camera explains), per-frame median reprojection px, rms_px, mode,
    keyframes, the init pair and its parallax."""
    log = log or (lambda *a: None)
    tracks = np.asarray(tracks, np.float64)
    N, F = tracks.shape[:2]
    vis_all = _visible(tracks)
    ks = _keyframes(vis_all, n_keyframes)
    bend = isinstance(distortion, str)
    if bend and distortion != 'auto':
        raise ValueError("distortion must be 'auto', None or (k1, k2)")
    k_given = (0.0, 0.0) if bend or distortion is None else tuple(float(v) for v in distortion)
    solve = (focal is None, bend, bend)
    prior = ((math.log(focal_prior[0]) if focal_prior else 0.0, 0.0, 0.0),
             (focal_prior[1] if focal_prior else math.inf, *K_SIGMA))
    starts = [Lens(float(f0), W, H, *k_given) for f0 in
              ([focal] if focal else ([focal_prior[0]] if focal_prior else []) + [focal_of_fov(v, W) for v in START_FOVS])]

    sub = _spread(tracks, vis_all, ks, SEARCH_PER_FRAME)
    pairs = _best_pairs(_flat(tracks, vis_all, starts[0])[sub], vis_all[sub], ks)
    best = pairs[0] if pairs else None
    par = best[3] if best else 0.0
    log(f'camera solve: {N} tracks x {F} frames, {len(ks)} keyframes, best pair parallax {par:.2f}px')

    # 1-2: the keyframe reconstruction, on part of the tracks. The lens is free from the first adjustment on
    def recon(nodal, seen=None):
        """The best reconstruction over the starting lenses (and pairs). For a tripod: on part of the tracks, or from
        that solve's lens on all of them (seen)."""
        use = sub if seen is None else np.arange(N)
        kt, kv = tracks[use], vis_all[use]
        got, tried = None, []

        def agreed(best, others):
            return any(r['start'] != best['start'] and abs(math.log(r['lens'].f / best['lens'].f)) < 0.01 and
                       robust_score(r['every'], _limit(r, best)) < 1.02 * robust_score(best['every'], _limit(r, best)) for r in others)
        free = not (nodal or focal or focal_prior)
        ways = [None] if nodal else list(dict.fromkeys(q[1:3] for q in pairs))
        # two lenses from each starting pair; the other lenses only while nothing has worked
        for k, (ln, pair) in enumerate([(seen['lens'], None)] if seen else [(ln, q) for q in ways for ln in starts[:2]] +
                                       [(ln, q) for ln in starts[2:] for q in ways]):
            if got is not None and not nodal and k >= 2 * len(ways):
                break
            try:
                kw = dict(prior=prior, log=log, outlier_px=outlier_px)
                r = (_reconstruct_nodal(kt, kv, ks, ln, solve, **kw) if nodal else
                     _reconstruct(kt, kv, ks, pair, ln, solve, **kw))
            except (cv2.error, np.linalg.LinAlgError):
                r = None
            if r is None or r['n_frames'] < max(3, len(ks) // 2):
                continue
            r['use'], r['start'] = use, (ln.f, pair)
            tried.append(r)
            if got is None or _better(r, got):
                got = r
            # done once nearly everything is explained; a lens that was not given needs a second start that agrees
            if _clean(got) and (focal or focal_prior or agreed(got, tried)) or nodal and k and got['score'] > 1.0:
                break
        if got is None or not free:
            return got
        # On a real shot a wrong lens can fit half the tracks well and look finished (a 15 deg lens came out
        # as 81 deg, "+-1.7%"). So slide that solution to other lenses and keep what explains the most
        far = lambda a, b: abs(math.log(a / b)) > SAME_LENS
        held = []
        for _ in range(0 if _clean(got) and agreed(got, tried) else 2):
            base = got
            for f1 in (focal_of_fov(v, W) for v in LADDER_FOVS):
                if all(far(f1, t['lens'].f) for t in tried) and all(far(f1, h) for h in held):
                    held.append(f1)
                    r = _slide_lens(kt, kv, ks, base, f1, solve, prior, log, outlier_px)
                    if r is not None:
                        r['use'] = use
                        tried.append(r)
                        if _better(r, got):
                            got = r
            if got is base:
                break
            held = []
        score = lambda r: robust_score(r['every'], _limit(*tried))
        got = min(tried, key=score)
        # a bend can also hide a wrong lens. Real lenses that need one still win against the same lens without
        if bend and (got['lens'].k1 or got['lens'].k2):
            base = got
            for s in (1.0, 0.85, 1.18):
                r = _slide_lens(kt, kv, ks, base, s * base['lens'].f, solve, prior, log, outlier_px, straight=True)
                if r is not None:
                    r['use'] = use
                    tried.append(r)
                    if score(r) < (1.003 if got is base else 1.0) * score(got):
                        got = r
        got['rivals'] = [t['lens'].f for t in tried if score(t) < RIVAL * score(got) and
                         t['n_frames'] >= got['n_frames'] and far(t['lens'].f, got['lens'].f)]
        return got

    if mode == 'nodal' or best is None:
        rec = recon(True)
        rec = rec and recon(True, rec) or rec
    elif mode == 'free':
        rec = recon(False)
    else:
        # parallax by homography also shows up when a tripod shot was filmed through a bent lens. So see
        # whether turning alone, with the lens free to bend, explains the tracks: nearly all of them, and it is a tripod
        still = recon(True)
        if still is not None and not _clean(still) and still['median'] < 0.5:        # ask all tracks before giving it up
            still = recon(True, still) or still
        moving = recon(False) if still is None or not _clean(still) else None
        # moving must fit better and explain more: on a tripod shot a few far tracks always look like parallax
        if moving is not None and (still is None or moving['median'] < 0.87 * still['median'] and
                                   moving['score'] < still['score']):
            rec = moving
        else:
            rec = still if still is None or len(still['use']) == N else recon(True, still) or still
    if rec is None:
        raise RuntimeError('camera solve failed: no reconstruction')
    nodal = rec['nodal']
    mode = 'nodal' if nodal else 'free'
    if bend:
        solve, r = _lens_terms(tracks[rec['use']], rec, solve, prior, log)
        rec.update(R=r['R'], T=r['T'], X=r['X'], lens=r['lens'])
    Rs, Ts, lens, vis = rec['R'], rec['T'], rec['lens'], vis_all.copy()
    Xs = {int(rec['use'][p]): X for p, X in rec['X'].items()}
    vis[rec['use']] = rec['vis']
    fix = min(Rs)

    # 3: every other frame, then all points, then the full bundle adjustment
    def register(frames):
        flat = _flat(tracks, vis_all, lens)
        for c in sorted(frames, key=lambda c: min(abs(c - k) for k in Rs)):
            near = min(Rs, key=lambda r_: abs(r_ - c))
            if nodal:
                R = _register_nodal(flat, vis, Xs, c, lens, Rs[near], near)
                if R is not None:
                    Rs[c], Ts[c] = R, np.zeros(3)
            else:
                res = _register(flat, vis, Xs, c, lens.K, guess=(Rs[near], Ts[near]))
                if res is not None:
                    Rs[c], Ts[c] = res[0], res[1]
        return flat

    flat = register(set(range(F)) - set(Rs))
    rest = [p for p in range(N) if p not in Xs]
    Xs.update(_directions(flat, vis, Rs, lens, rest) if nodal else
              _triangulate(flat, vis, Rs, Ts, lens.K, sorted(Rs), rest))
    _select_inliers(tracks, vis_all, vis, Rs, Ts, Xs, lens, outlier_px, nodal)
    # settle on part of the tracks first: the full adjustment then only has the last bit left to do
    part = [p for p in _spread(tracks, vis, sorted(Rs), POLISH_PER_FRAME).tolist() if p in Xs]
    if len(part) < 0.6 * len(Xs):
        r = _adjust(tracks, vis, Rs, Ts, {p: Xs[p] for p in part}, lens, fix, solve, nodal=nodal, prior=prior, fine=True)
        Rs, Ts, lens = r['R'], r['T'], r['lens']
        flat = _flat(tracks, vis_all, lens)
        Xs.update(_directions(flat, vis, Rs, lens, list(Xs)) if nodal else
                  _triangulate(flat, vis, Rs, Ts, lens.K, sorted(Rs), list(Xs)))
        Xs.update(r['X'])
        _select_inliers(tracks, vis_all, vis, Rs, Ts, Xs, lens, outlier_px, nodal)
    # full bundle adjustment, choosing the inliers again until next to none change side
    for turn in range(5):
        # each round ends once an iteration gains less than 1e-5 of the cost; the next starts from there
        r = _adjust(tracks, vis, Rs, Ts, Xs, lens, fix, solve, nodal=nodal, prior=prior, fine=True, tol=1e-5, max_iter=20)
        Rs, Ts, Xs, lens, sigma = r['R'], r['T'], r['X'], r['lens'], r['sigma']
        again = False
        if solve[1] and np.linalg.norm(lens.distort(np.zeros((1, 2)))) < 0.1:  # moves no corner by 0.1 px: no bend
            lens, solve, again = lens.with_(k1=0.0, k2=0.0), (solve[0], False, False), True
        weak = _weak_frames(tracks, vis_all, Rs, Ts, Xs, lens, outlier_px, nodal, fix)
        for c in weak:                                           # wrongly placed, or too little to go by
            del Rs[c], Ts[c]
            vis[:, c] = vis_all[:, c]
        if weak and turn < 3:                                    # a second chance, from the better solve
            register(weak)
            again = True
        moved = _select_inliers(tracks, vis_all, vis, Rs, Ts, Xs, lens, outlier_px, nodal)
        if not again and moved <= 1e-4 * vis.sum():
            break
    f_sigma = None if focal else float(sigma[0])
    rivals = sorted(rec.get('rivals', []))
    source = 'given' if focal else 'measured' if f_sigma <= MEASURED_BELOW and not rivals else 'inferred'
    if rivals:
        log('    WARNING: other lenses explain the shot about as well: ' +
            ', '.join(f'{2 * math.degrees(math.atan(W / 2 / f)):.0f} deg' for f in rivals) + '. Give the lens if known')
    if focal_prior and not focal:
        f_sigma = 1.0 / math.hypot(1.0 / max(f_sigma, 1e-9), 1.0 / focal_prior[1])
    k_source = ('assumed none' if distortion is None else 'given' if not bend else
                'measured' if solve[1] else 'none needed')

    R_wc = np.full((F, 3, 3), np.nan)
    t_wc = np.full((F, 3), np.nan)
    for c in Rs:
        R_wc[c], t_wc[c] = Rs[c], Ts[c]
    pts = np.full((N, 3), np.nan)
    for p, X in Xs.items():
        pts[p] = X
    ep, ec, ev = _obs_errors(tracks, vis, Rs, Ts, Xs, lens, nodal)
    per_frame = np.array([np.median(ev[ec == c]) if (ec == c).any() else np.nan for c in range(F)])
    far = np.zeros(0) if nodal else _far_errors(tracks, vis_all, Rs, Ts, Xs, lens)
    follow = float((len(ev) + np.sum(far <= outlier_px)) / max(1, vis_all[:, sorted(Rs)].sum()))
    dropped = len(_obs_errors(tracks, vis_all, Rs, Ts, Xs, lens, nodal)[2]) - len(ev)
    out = dict(R_wc=R_wc, t_wc=t_wc, lens=lens, K=lens.K, focal=lens.f, W=W, H=H, points=pts, mode=mode,
               focal_sigma_pct=None if f_sigma is None else 100.0 * f_sigma, focal_source=source, focal_rivals=rivals,
               distortion=(lens.k1, lens.k2), distortion_source=k_source,
               per_frame_px=per_frame, rms_px=float(np.sqrt(np.mean(ev ** 2))) if len(ev) else None,
               median_px=float(np.median(ev)) if len(ev) else None, n_registered=len(Rs), n_points=len(Xs),
               dropped_obs=dropped, follow=follow, keyframes=ks, init_pair=None if nodal else [int(best[1]), int(best[2])],
               parallax_px=par)
    log(f'camera solve done: {mode}, f={lens.f:.1f}px ({source}' + (f', +-{100 * f_sigma:.2f}%' if f_sigma else '') +
        f'), distortion ({lens.k1:+.4f}, {lens.k2:+.4f}) {k_source}, {len(Rs)}/{F} frames, {len(Xs)} points, '
        f'median {out["median_px"]:.3f}px, rms {out["rms_px"]:.3f}px, {dropped} outlier observations')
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
