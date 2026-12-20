"""Model-based rigid tracking: resection-intersection with Levenberg-Marquardt.

Unknowns per object: a pose per frame (object -> camera, acting on scale*X), held smooth by an
acceleration prior (a discrete smoothing spline), and a 3D anchor per point track (object space),
re-estimated between pose steps with a prior that keeps it on the mesh surface along the normal
but lets it slide along the surface.

Residuals (robust Cauchy, IRLS):
  tracks      pi(pose_f, X_k) - u_kf                                   px
  silhouette  n_c . (pi(pose_f, X_rim) - c), model->image and image->model   px
  pins        pi(pose_f, X_pin) - u_pin                                px
  smoothness  2nd differences of rotation (rad) and of the centroid path (m)

Pose updates are left perturbations about the object's centroid in camera space:
  R <- exp(w) R ;  p <- p + d  (centroid p = s R c + t)
so rotation and translation are decoupled and the centroid prior acts on d alone.
"""
import numpy as np
from scipy.spatial import cKDTree

from ..camera import rodrigues, rvec_of
from ..segment import contour_samples


def skew(v):
    S = np.zeros(v.shape[:-1] + (3, 3))
    S[..., 0, 1], S[..., 0, 2] = -v[..., 2], v[..., 1]
    S[..., 1, 0], S[..., 1, 2] = v[..., 2], -v[..., 0]
    S[..., 2, 0], S[..., 2, 1] = -v[..., 1], v[..., 0]
    return S


def expso3(w):
    return rodrigues(w)


def logso3(R):
    return rvec_of(R)


def proj_jac(K, Xc):
    """Xc (n,3) camera coords -> uv (n,2), d uv / d Xc (n,2,3)."""
    x, y, z = Xc[:, 0], Xc[:, 1], Xc[:, 2]
    iz = 1.0 / z
    fx, fy, cx, cy = K[0, 0], K[1, 1], K[0, 2], K[1, 2]
    uv = np.c_[fx * x * iz + cx, fy * y * iz + cy]
    J = np.zeros((len(z), 2, 3))
    J[:, 0, 0] = fx * iz
    J[:, 0, 2] = -fx * x * iz * iz
    J[:, 1, 1] = fy * iz
    J[:, 1, 2] = -fy * y * iz * iz
    return uv, J


def cauchy_w(r_over_sigma):
    return 1.0 / (1.0 + r_over_sigma ** 2)


class RigidSolver:
    def __init__(self, obj, K, masks, rv, tv, tracks=None, conf=None, seeds=None, pins=None,
                 sig_track=1.5, sig_sil=2.0, w_sil=1.0, sig_rot=0.003, sig_pos=0.0005,
                 sig_normal=0.004, sil_step=3, sil_max=700, sil_gate=30.0, log=print):
        self.ob = obj
        self.K = np.asarray(K, float)
        self.F = len(rv)
        self.H_img, self.W_img = masks.shape[1:]
        self.R = np.array([rodrigues(r) for r in rv])
        self.t = np.array(tv, float)
        self.s = obj.scale
        self.c_obj = obj.V.mean(0)
        self.log = log
        self.sig_track, self.sig_sil, self.w_sil = sig_track, sig_sil, w_sil
        self.sig_rot, self.sig_pos, self.sig_normal = sig_rot, sig_pos, sig_normal
        self.sil_max, self.sil_gate = sil_max, sil_gate
        self.img_ct = [contour_samples(masks[i], step=sil_step) for i in range(self.F)]
        self.trees = [cKDTree(P) if len(P) > 10 else None for P, _ in self.img_ct]
        self.pins = pins or []
        if tracks is not None and len(tracks):
            self.T = np.asarray(tracks, float)
            self.Cf = np.nan_to_num(np.asarray(conf, float)) if conf is not None else np.isfinite(self.T[..., 0]).astype(float)
            self.q = np.asarray(seeds, int)
            self.alive = np.ones(len(self.T), bool)
        else:
            self.T = np.zeros((0, self.F, 2)); self.Cf = np.zeros((0, self.F)); self.q = np.zeros(0, int)
            self.alive = np.zeros(0, bool)
        self.X = None
        self.sil = [None] * self.F
        self.rng = np.random.default_rng(0)

    # ------------------------------------------------------------------ state helpers
    def centroid(self):
        return self.s * self.R @ self.c_obj + self.t

    def rvecs(self):
        return np.array([logso3(R) for R in self.R])

    def cam_pts(self, f, X):
        return self.s * X @ self.R[f].T + self.t[f]

    # ------------------------------------------------------------------ anchors
    def lift(self):
        """Ray-cast every track at its query frame with the current pose."""
        N = len(self.T)
        X = np.full((N, 3), np.nan); Nn = np.full((N, 3), np.nan)
        for q in np.unique(self.q):
            sel = np.where(self.q == q)[0]
            uv = self.T[sel, q]
            ok = np.isfinite(uv[:, 0])
            if not ok.any():
                continue
            Xh, Nh = self.ob.raycast(self.K[q], logso3(self.R[q]), self.t[q], uv[ok])
            # orient normals towards the camera at the query frame (first hit is front-facing)
            Xc = self.cam_pts(q, np.nan_to_num(Xh))
            nc = Nh @ self.R[q].T
            flip = (nc * Xc).sum(1) > 0
            Nh[flip] *= -1
            X[sel[ok]], Nn[sel[ok]] = Xh, Nh
        self.X, self.X0, self.Xn = X, X.copy(), Nn
        self.alive &= np.isfinite(X[:, 0])
        return self.alive.sum()

    def visible(self, f, idx):
        """Track validity at frame f: observed, confident, anchor front-facing."""
        X = self.X[idx]
        Xc = self.cam_pts(f, X)
        nc = self.Xn[idx] @ self.R[f].T
        front = (nc * Xc).sum(1) < 0
        return front & np.isfinite(self.T[idx, f, 0]) & (self.Cf[idx, f] > 0)

    def intersect(self, iters=2):
        """Re-estimate anchors from all observations (normal prior to the surface)."""
        idx = np.where(self.alive)[0]
        if not len(idx):
            return
        wp = (self.s / self.sig_normal) ** 2   # prior in object units
        for _ in range(iters):
            H = np.zeros((len(idx), 3, 3)); g = np.zeros((len(idx), 3))
            for f in range(self.F):
                v = self.visible(f, idx)
                if not v.any():
                    continue
                ii = idx[v]
                Xc = self.cam_pts(f, self.X[ii])
                uv, Ju = proj_jac(self.K[f], Xc)
                r = uv - self.T[ii, f]
                w = cauchy_w(np.linalg.norm(r, axis=1) / self.sig_track) * self.Cf[ii, f] / self.sig_track ** 2
                J = Ju @ (self.s * self.R[f])
                H[v] += np.einsum('nai,n,naj->nij', J, w, J)
                g[v] += np.einsum('nai,n,na->ni', J, w, r)
            nn = self.Xn[idx]
            d = ((self.X[idx] - self.X0[idx]) * nn).sum(1)
            H += wp * nn[:, :, None] * nn[:, None, :] + 1e-3 * wp * np.eye(3) * 1e-3
            g += wp * d[:, None] * nn
            dX = -np.linalg.solve(H + 1e-9 * np.eye(3), g[..., None])[..., 0]
            self.X[idx] += dX

    # ------------------------------------------------------------------ silhouettes
    def update_sil(self, frames=None):
        W, H = self.W_img, self.H_img
        for f in (range(self.F) if frames is None else frames):
            tree = self.trees[f]
            if tree is None:
                self.sil[f] = None
                continue
            P, Nn = self.img_ct[f]
            vi, uv = self.ob.rim(self.K[f], logso3(self.R[f]), self.t[f], W, H)
            inb = (uv[:, 0] > 4) & (uv[:, 0] < W - 5) & (uv[:, 1] > 4) & (uv[:, 1] < H - 5)
            vi, uv = vi[inb], uv[inb]
            if len(vi) < 10:
                self.sil[f] = None
                continue
            if len(vi) > 4 * self.sil_max:
                k = self.rng.choice(len(vi), 4 * self.sil_max, replace=False)
                vi, uv = vi[k], uv[k]
            # model -> image
            d, j = tree.query(uv)
            ok = d < self.sil_gate
            a = np.where(ok)[0]
            if len(a) > self.sil_max:
                a = self.rng.choice(a, self.sil_max, replace=False)
            XA, cA, nA = self.ob.V[vi[a]], P[j[a]], Nn[j[a]]
            # image -> model
            rt = cKDTree(uv)
            d2, i2 = rt.query(P)
            b = np.where(d2 < self.sil_gate)[0]
            if len(b) > self.sil_max:
                b = self.rng.choice(b, self.sil_max, replace=False)
            XB, cB, nB = self.ob.V[vi[i2[b]]], P[b], Nn[b]
            self.sil[f] = (np.r_[XA, XB], np.r_[cA, cB], np.r_[nA, nB])

    # ------------------------------------------------------------------ normal equations
    def _frame_terms(self, f, R, t, want_jac=True):
        """Returns (H6, g6, cost, stats) for frame f at pose (R, t)."""
        Hf = np.zeros((6, 6)); gf = np.zeros(6); cost = 0.0
        p = self.s * R @ self.c_obj + t
        st = {}
        # tracks
        if self.X is not None and self.alive.any():
            idx = np.where(self.alive)[0]
            Xc0 = self.s * self.X[idx] @ R.T + t
            nc = self.Xn[idx] @ R.T
            v = ((nc * Xc0).sum(1) < 0) & np.isfinite(self.T[idx, f, 0]) & (self.Cf[idx, f] > 0)
            ii = idx[v]
            if len(ii):
                Xc = Xc0[v]
                uv, Ju = proj_jac(self.K[f], Xc)
                r = uv - self.T[ii, f]
                e = np.linalg.norm(r, axis=1)
                s2 = (e / self.sig_track) ** 2
                cf = self.Cf[ii, f]
                cost += (cf * np.log1p(s2)).sum()
                st['trk_n'] = len(ii); st['trk_med'] = float(np.median(e))
                if want_jac:
                    w = cauchy_w(e / self.sig_track) * cf / self.sig_track ** 2
                    A = np.zeros((len(ii), 3, 6))
                    A[:, :, :3] = -skew(Xc - p)
                    A[:, :, 3:] = np.eye(3)
                    J = Ju @ A
                    Hf += np.einsum('nai,n,naj->ij', J, w, J)
                    gf += np.einsum('nai,n,na->i', J, w, r)
        # silhouettes
        sl = self.sil[f]
        if sl is not None and self.w_sil > 0:
            X, c, n = sl
            Xc = self.s * X @ R.T + t
            uv, Ju = proj_jac(self.K[f], Xc)
            r = ((uv - c) * n).sum(1)
            s2 = (r / self.sig_sil) ** 2
            cost += self.w_sil * np.log1p(s2).sum()
            st['sil_n'] = len(r); st['sil_med'] = float(np.median(np.abs(r)))
            if want_jac:
                w = self.w_sil * cauchy_w(r / self.sig_sil) / self.sig_sil ** 2
                A = np.zeros((len(r), 3, 6))
                A[:, :, :3] = -skew(Xc - p)
                A[:, :, 3:] = np.eye(3)
                J = np.einsum('na,nai,nij->nj', n, Ju, A)
                Hf += np.einsum('ni,n,nj->ij', J, w, J)
                gf += np.einsum('ni,n,n->i', J, w, r)
        # pins: {'frame': i, 'X': obj xyz, 'uv': [u, v], 'sigma': px}
        for pn in self.pins:
            if pn['frame'] != f:
                continue
            X = np.asarray(pn['X'], float)[None]
            Xc = self.s * X @ R.T + t
            uv, Ju = proj_jac(self.K[f], Xc)
            sg = pn.get('sigma', 1.0)
            r = (uv - np.asarray(pn['uv'], float)[None])[0]
            cost += 10 * (r @ r) / sg ** 2
            if want_jac:
                A = np.zeros((3, 6)); A[:, :3] = -skew(Xc[0] - p); A[:, 3:] = np.eye(3)
                J = Ju[0] @ A
                Hf += 10 * J.T @ J / sg ** 2
                gf += 10 * J.T @ r / sg ** 2
        return Hf, gf, cost, st

    def _prior_terms(self, R, t, H=None, g=None):
        """Acceleration prior on rotation (rad) and centroid (m)."""
        F = self.F
        cost = 0.0
        p = np.einsum('fij,j->fi', self.s * R, self.c_obj) + t
        wr, wt = 1.0 / self.sig_rot ** 2, 1.0 / self.sig_pos ** 2
        for f in range(1, F - 1):
            er = logso3(R[f + 1] @ R[f].T) - logso3(R[f] @ R[f - 1].T)
            ep = p[f + 1] - 2 * p[f] + p[f - 1]
            cost += wr * er @ er + wt * ep @ ep
            if H is not None:
                for a, ca in ((f + 1, 1.0), (f, -2.0), (f - 1, 1.0)):
                    g[6 * a:6 * a + 3] += wr * ca * er
                    g[6 * a + 3:6 * a + 6] += wt * ca * ep
                    for b, cb in ((f + 1, 1.0), (f, -2.0), (f - 1, 1.0)):
                        H[6 * a:6 * a + 3, 6 * b:6 * b + 3] += wr * ca * cb * np.eye(3)
                        H[6 * a + 3:6 * a + 6, 6 * b + 3:6 * b + 6] += wt * ca * cb * np.eye(3)
        return cost

    def total_cost(self, R, t):
        c = sum(self._frame_terms(f, R[f], t[f], want_jac=False)[2] for f in range(self.F))
        return c + self._prior_terms(R, t)

    def _apply(self, dx):
        R = self.R.copy(); t = self.t.copy()
        p = np.einsum('fij,j->fi', self.s * R, self.c_obj) + t
        for f in range(self.F):
            w, d = dx[6 * f:6 * f + 3], dx[6 * f + 3:6 * f + 6]
            Rn = expso3(w) @ R[f]
            pn = p[f] + d
            R[f] = Rn
            t[f] = pn - self.s * Rn @ self.c_obj
        return R, t

    def lm(self, iters=5, lam=1e-3):
        F = self.F
        cur = self.total_cost(self.R, self.t)
        for it in range(iters):
            H = np.zeros((6 * F, 6 * F)); g = np.zeros(6 * F)
            for f in range(F):
                Hf, gf, _, _ = self._frame_terms(f, self.R[f], self.t[f])
                H[6 * f:6 * f + 6, 6 * f:6 * f + 6] += Hf
                g[6 * f:6 * f + 6] += gf
            self._prior_terms(self.R, self.t, H, g)
            D = np.diag(H).copy() + 1e-9
            for _ in range(8):
                dx = -np.linalg.solve(H + lam * np.diag(D), g)
                Rn, tn = self._apply(dx)
                new = self.total_cost(Rn, tn)
                if new < cur:
                    self.R, self.t = Rn, tn
                    lam = max(lam / 3, 1e-7)
                    cur = new
                    break
                lam *= 5
            else:
                break
        return cur

    # ------------------------------------------------------------------ driver
    def stats(self):
        out = []
        for f in range(self.F):
            _, _, _, st = self._frame_terms(f, self.R[f], self.t[f], want_jac=False)
            out.append(st)
        return out

    def prune_tracks(self, thr=4.0, min_obs=4):
        """Drop tracks whose median reprojection error is large (drift onto dust, wrong anchor)."""
        idx = np.where(self.alive)[0]
        errs = [[] for _ in idx]
        pos = {k: n for n, k in enumerate(idx)}
        for f in range(self.F):
            v = self.visible(f, idx)
            ii = idx[v]
            if not len(ii):
                continue
            uv, _ = proj_jac(self.K[f], self.cam_pts(f, self.X[ii]))
            e = np.linalg.norm(uv - self.T[ii, f], axis=1)
            for k, ee in zip(ii, e):
                errs[pos[k]].append(ee)
        med = np.array([np.median(e) if len(e) >= min_obs else np.inf for e in errs])
        bad = med > thr
        self.alive[idx[bad]] = False
        return int(bad.sum()), med

    def relift(self):
        """Re-cast alive tracks at their query frame with the current pose (new surface anchor)."""
        alive = self.alive.copy()
        self.lift()
        self.alive &= alive

    def solve(self, outer=6, inner=4, pre=3, prune=(None, 10.0, 6.0, 4.0), gates=(60.0, 40.0, 25.0, 20.0),
              relift_at=(2,), use_tracks=True, log_every=1):
        """pre: silhouette-only outer iterations first (absolute pose), then tracks are lifted onto
        the mesh with those poses and everything is solved jointly. Track pruning starts only once
        anchors have been re-estimated, and uses max(threshold, 3 x median track error)."""
        tracks_on = use_tracks and len(self.T)
        X_saved = self.X
        self.X = None
        for o in range(pre + outer):
            joint = tracks_on and o >= pre
            k = o - pre if joint else o
            self.sil_gate = gates[min(o, len(gates) - 1)]
            self.update_sil()
            if joint and k == 0:
                self.X = X_saved
                n = self.lift()
                self.log(f'    lifted {n} tracks')
            if joint and k in relift_at:
                self.relift()
            if joint:
                self.intersect()
            c = self.lm(inner)
            nb = 0
            if joint and prune[min(k, len(prune) - 1)] is not None:
                _, med = self.prune_tracks(np.inf)
                fin = med[np.isfinite(med)]
                thr = max(prune[min(k, len(prune) - 1)], 3 * float(np.median(fin))) if len(fin) else np.inf
                nb, _ = self.prune_tracks(thr)
            o_label = f'{"joint" if joint else "sil"} {k}'
            if o % log_every == 0 or o == pre + outer - 1:
                st = self.stats()
                tm = [s['trk_med'] for s in st if 'trk_med' in s]
                sm = [s['sil_med'] for s in st if 'sil_med' in s]
                self.log(f'    {o_label}: cost {c:.4g}  tracks alive {self.alive.sum()} (-{nb})  '
                         f'track med px {np.median(tm) if tm else float("nan"):.2f}  sil med px {np.median(sm) if sm else float("nan"):.2f}')
        return self.rvecs(), self.t.copy()
