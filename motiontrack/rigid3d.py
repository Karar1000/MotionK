"""Model-based rigid 6DoF tracking of a mesh object (GeoTracker / FoundationPose-style, classical).

Per object:
  1. sequential pass from an anchor frame (both directions):
       tracked features -> 3D by ray casting the mesh at the known pose -> robust PnP,
       then refine with feature + silhouette-edge terms (ICP on the outline).
  2. bundle adjustment over all frames: per-frame pose + per-track 3D point (free to slide on
     the surface, held to it along the normal) + silhouette edges + pins + smoothness.
Scale is a constant per object (gauge: it cannot be seen in images; depth absorbs it).
"""
import numpy as np
import cv2
from scipy.optimize import least_squares
from scipy.sparse import lil_matrix, csr_matrix
from scipy.spatial import cKDTree

from .camera import rodrigues, rvec_of, project
from .segment import contour_samples


# --------------------------------------------------------------------------- utilities
def batch_rodrigues(r):
    r = np.asarray(r, np.float64)
    th = np.linalg.norm(r, axis=-1, keepdims=True)
    k = r / np.maximum(th, 1e-12)
    th = th[..., None]
    Kx = np.zeros(r.shape[:-1] + (3, 3))
    Kx[..., 0, 1], Kx[..., 0, 2] = -k[..., 2], k[..., 1]
    Kx[..., 1, 0], Kx[..., 1, 2] = k[..., 2], -k[..., 0]
    Kx[..., 2, 0], Kx[..., 2, 1] = -k[..., 1], k[..., 0]
    I = np.eye(3)
    return I + np.sin(th) * Kx + (1 - np.cos(th)) * (Kx @ Kx)


def proj_many(K, R, t, X):
    """R (n,3,3), t (n,3), X (n,3) scaled object points, K (n,3,3) or (3,3)."""
    Xc = np.einsum('nij,nj->ni', R, X) + t
    z = Xc[:, 2]
    if K.ndim == 2:
        f = np.array([K[0, 0], K[1, 1]]); c = np.array([K[0, 2], K[1, 2]])
        return Xc[:, :2] / z[:, None] * f + c, z
    f = np.c_[K[:, 0, 0], K[:, 1, 1]]; c = np.c_[K[:, 0, 2], K[:, 1, 2]]
    return Xc[:, :2] / z[:, None] * f + c, z


class EdgeData:
    """Contour samples of the observed object mask in one frame."""

    def __init__(self, mask, step=3, border=4):
        self.P, self.N = contour_samples(mask, step=step, border=border)
        self.tree = cKDTree(self.P) if len(self.P) else None


def edge_correspondences(obj, K, rv, t, ed, W, H, gate=25.0, symmetric=True):
    """Returns (vertex ids, target points q, normals n) for point-to-line edge residuals."""
    if ed.tree is None:
        return np.zeros(0, int), np.zeros((0, 2)), np.zeros((0, 2))
    vid, uv = obj.rim(K, rv, t, W, H)
    inb = (uv[:, 0] > 3) & (uv[:, 0] < W - 4) & (uv[:, 1] > 3) & (uv[:, 1] < H - 4)
    vid, uv = vid[inb], uv[inb]
    if len(vid) == 0:
        return np.zeros(0, int), np.zeros((0, 2)), np.zeros((0, 2))
    d, j = ed.tree.query(uv, distance_upper_bound=gate)
    ok = np.isfinite(d)
    V1, Q1, N1 = vid[ok], ed.P[j[ok]], ed.N[j[ok]]
    # thin model rim points: keep one per ~2 px
    if symmetric:
        tr = cKDTree(uv)
        d2, j2 = tr.query(ed.P, distance_upper_bound=gate)
        ok2 = np.isfinite(d2)
        V2, Q2, N2 = vid[j2[ok2]], ed.P[ok2], ed.N[ok2]
        return np.r_[V1, V2], np.r_[Q1, Q2], np.r_[N1, N2]
    return V1, Q1, N1


# --------------------------------------------------------------------------- tracker
class RigidTracker:
    def __init__(self, obj, cam, frames, masks, tracks, pins=None, log=print):
        """obj: MeshObject; cam: Camera at working res; frames: list of frame numbers;
        masks: (F,H,W) uint8 observed masks of THIS object; tracks: (N,F,2) 2D tracks inside it;
        pins: list of dict(frame=, uv=(u,v), X=(x,y,z) object space)."""
        self.obj, self.cam, self.frames = obj, cam, list(frames)
        self.F = len(self.frames)
        self.W, self.H = cam.W, cam.H
        self.masks = masks
        self.tracks = tracks
        self.pins = pins or []
        self.log = log
        self.edges = [EdgeData(m) for m in masks]
        self.rv = np.zeros((self.F, 3))
        self.tv = np.zeros((self.F, 3))
        self.X = np.full((len(tracks), 3), np.nan)   # object-space track points
        self.Xn = np.full((len(tracks), 3), np.nan)  # surface normals at the lift
        # weights (sigmas, pixels at working res)
        self.sig_feat = 1.0
        self.sig_edge = 1.5
        self.sig_pin = 1.0
        self.edge_weight = 0.6

    # ---------------------------------------------------------------- single frame
    def _lift(self, i, ks):
        K = self.cam.K[i]
        X, Nn = self.obj.raycast(K, self.rv[i], self.tv[i], self.tracks[ks, i].astype(np.float64))
        ok = np.isfinite(X[:, 0])
        self.X[ks[ok]] = X[ok]
        self.Xn[ks[ok]] = Nn[ok]
        return ok

    def refine_frame(self, i, ks, iters=4, gate=25.0, prior=None, prior_sig=(0.02, 0.003)):
        """Refine pose i using tracks ks (with known X) and silhouette edges."""
        K = self.cam.K[i]
        uv_f = self.tracks[ks, i].astype(np.float64)
        Xf = self.obj.scale * self.X[ks]
        pins = [p for p in self.pins if p['frame'] == self.frames[i]]
        Xp = self.obj.scale * np.array([p['X'] for p in pins]).reshape(-1, 3)
        uvp = np.array([p['uv'] for p in pins], float).reshape(-1, 2)
        x = np.r_[self.rv[i], self.tv[i]]
        info = {}
        for it in range(iters):
            vid, q, n = edge_correspondences(self.obj, K, x[:3], x[3:], self.edges[i], self.W, self.H,
                                             gate=gate * (0.6 ** it) + 4)
            Xe = self.obj.scale * self.obj.V[vid]
            we = self.edge_weight / self.sig_edge

            def res(x):
                R = rodrigues(x[:3]); t = x[3:]
                out = []
                if len(Xf):
                    uv, _ = project(K, R, t, Xf)
                    out.append(((uv - uv_f) / self.sig_feat).ravel())
                if len(Xe):
                    uv, _ = project(K, R, t, Xe)
                    out.append(we * ((uv - q) * n).sum(1))
                if len(Xp):
                    uv, _ = project(K, R, t, Xp)
                    out.append(((uv - uvp) / self.sig_pin).ravel() * 3)
                if prior is not None:
                    out.append((x[:3] - prior[:3]) / prior_sig[0])
                    out.append((x[3:] - prior[3:]) / prior_sig[1])
                return np.concatenate(out) if out else np.zeros(1)

            r = least_squares(res, x, loss='soft_l1', f_scale=2.0, x_scale='jac', max_nfev=60)
            x = r.x
        self.rv[i], self.tv[i] = x[:3], x[3:]
        if len(Xf):
            uv, _ = project(K, rodrigues(x[:3]), x[3:], Xf)
            e = np.linalg.norm(uv - uv_f, axis=1)
            info['feat_med'] = float(np.median(e)); info['n_feat'] = int((e < 3).sum())
        info['n_edge'] = int(len(vid))
        return info

    def sequential(self, anchor, init_rv, init_tv, init_others=None, gate=40.0):
        """Anchor frame index with an initial pose; propagate forward and backward."""
        self.rv[anchor], self.tv[anchor] = init_rv, init_tv
        # refine the anchor on edges alone (pins too)
        self.refine_frame(anchor, np.zeros(0, int), iters=6, gate=gate)
        self.log(f'    anchor {self.frames[anchor]} refined')
        self.X[:] = np.nan
        vis = ~np.isnan(self.tracks[:, :, 0])
        for direction in (+1, -1):
            # reset lifted points per direction (lift on first use in this sweep)
            self.X[:] = np.nan
            i_prev = anchor
            rng = range(anchor + 1, self.F) if direction > 0 else range(anchor - 1, -1, -1)
            for i in rng:
                ks = np.where(vis[:, i_prev] & vis[:, i])[0]
                need = ks[np.isnan(self.X[ks, 0])]
                if len(need):
                    self._lift(i_prev, need)
                ks = ks[np.isfinite(self.X[ks, 0])]
                K = self.cam.K[i]
                x0r, x0t = self.rv[i_prev].copy(), self.tv[i_prev].copy()
                inl = ks
                if len(ks) >= 8:
                    ok, rv, tv, inliers = cv2.solvePnPRansac(
                        (self.obj.scale * self.X[ks]).astype(np.float64),
                        self.tracks[ks, i].astype(np.float64), K, None,
                        rvec=x0r.reshape(3, 1).copy(), tvec=x0t.reshape(3, 1).copy(),
                        useExtrinsicGuess=True, iterationsCount=300, reprojectionError=2.0,
                        confidence=0.999, flags=cv2.SOLVEPNP_ITERATIVE)
                    if ok and inliers is not None and len(inliers) >= 8:
                        self.rv[i], self.tv[i] = rv.ravel(), tv.ravel()
                        inl = ks[inliers.ravel()]
                    else:
                        self.rv[i], self.tv[i] = x0r, x0t
                else:
                    self.rv[i], self.tv[i] = x0r, x0t
                info = self.refine_frame(i, inl, iters=3, gate=20.0, prior=np.r_[x0r, x0t],
                                         prior_sig=(0.05, 0.01))
                if i % 10 == 0 or i == self.F - 1 or i == 0:
                    self.log(f'    f{self.frames[i]}: {len(ks)} tracks, {len(inl)} inliers, '
                             f'feat med {info.get("feat_med", -1):.2f}px, edges {info["n_edge"]}')
                i_prev = i

    # ---------------------------------------------------------------- bundle adjustment
    def lift_all(self):
        """Lift every track once, at the middle of its span, from the current poses."""
        vis = ~np.isnan(self.tracks[:, :, 0])
        self.X[:] = np.nan
        first = vis.argmax(1)
        last = self.F - 1 - vis[:, ::-1].argmax(1)
        mid = (first + last) // 2
        # snap mid to an observed frame
        for i in range(self.F):
            ks = np.where((mid == i))[0]
            ks = ks[vis[ks, i]]
            if len(ks):
                self._lift(i, ks)
        return np.isfinite(self.X[:, 0])

    def bundle_adjust(self, outer=3, gate=20.0, sig_n=0.004, sig_t=0.05,
                      acc_r=0.004, acc_t=0.0008, max_nfev=60):
        obj, F = self.obj, self.F
        s = obj.scale
        okX = np.isfinite(self.X[:, 0])
        kid = np.where(okX)[0]
        T = len(kid)
        X0 = self.X[kid].copy()
        N0 = self.Xn[kid].copy()
        vis = ~np.isnan(self.tracks[kid, :, 0])
        ok_k, ok_i = np.nonzero(vis)
        uv_obs = self.tracks[kid[ok_k], ok_i].astype(np.float64)
        Kf = self.cam.K
        pins = [(self.frames.index(p['frame']), np.array(p['X'], float), np.array(p['uv'], float))
                for p in self.pins if p['frame'] in self.frames]
        for o in range(outer):
            # edge correspondences from the current poses
            E_i, E_v, E_q, E_n = [], [], [], []
            for i in range(F):
                v, q, n = edge_correspondences(obj, Kf[i], self.rv[i], self.tv[i], self.edges[i],
                                               self.W, self.H, gate=gate * (0.7 ** o) + 4)
                E_i.append(np.full(len(v), i)); E_v.append(v); E_q.append(q); E_n.append(n)
            E_i = np.concatenate(E_i); E_v = np.concatenate(E_v)
            E_q = np.concatenate(E_q); E_n = np.concatenate(E_n)
            XE = s * obj.V[E_v]
            nO, nE, nP = len(ok_k), len(E_i), len(pins)
            nS = max(F - 2, 0)
            n_par = 6 * F + 3 * T
            we = self.edge_weight / self.sig_edge

            def unpack(x):
                P = x[:6 * F].reshape(F, 6)
                D = x[6 * F:].reshape(T, 3)
                return P, D

            def fun(x):
                P, D = unpack(x)
                R = batch_rodrigues(P[:, :3])
                t = P[:, 3:]
                Xo = s * (X0[ok_k] + D[ok_k])
                uv, _ = proj_many(Kf[ok_i], R[ok_i], t[ok_i], Xo)
                r1 = ((uv - uv_obs) / self.sig_feat).ravel()
                r2 = (D * N0).sum(1) / sig_n
                r3 = (D / sig_t).ravel()
                uvE, _ = proj_many(Kf[E_i], R[E_i], t[E_i], XE)
                r4 = we * ((uvE - E_q) * E_n).sum(1)
                out = [r1, r2, r3, r4]
                if nP:
                    for (i, Xp, uvp) in pins:
                        u, _ = project(Kf[i], R[i], t[i], s * Xp[None])
                        out.append(3 * (u[0] - uvp) / self.sig_pin)
                if nS:
                    acc = P[:-2] - 2 * P[1:-1] + P[2:]
                    out.append((acc[:, :3] / acc_r).ravel())
                    out.append((acc[:, 3:] / acc_t).ravel())
                return np.concatenate(out)

            # sparsity (COO)
            RR, CC = [], []
            def add(r, c):
                RR.append(np.asarray(r).ravel()); CC.append(np.asarray(c).ravel())
            r0 = 0
            ob = np.arange(nO)
            for c in range(2):
                for p6 in range(6):
                    add(r0 + 2 * ob + c, 6 * ok_i + p6)
                for p3 in range(3):
                    add(r0 + 2 * ob + c, 6 * F + 3 * ok_k + p3)
            r0 += 2 * nO
            tt = np.arange(T)
            for p3 in range(3):
                add(r0 + tt, 6 * F + 3 * tt + p3)
            r0 += T
            for p3 in range(3):
                add(r0 + 3 * tt + p3, 6 * F + 3 * tt + p3)
            r0 += 3 * T
            for p6 in range(6):
                add(r0 + np.arange(nE), 6 * E_i + p6)
            r0 += nE
            for j, (i, _, _) in enumerate(pins):
                for c in range(2):
                    add(np.full(6, r0 + 2 * j + c), 6 * i + np.arange(6))
            r0 += 2 * nP
            aa = np.arange(nS)
            for p6 in range(6):
                row = r0 + (aa * 3 + p6 if p6 < 3 else 3 * nS + aa * 3 + (p6 - 3))
                for di in range(3):
                    add(row, 6 * (aa + di) + p6)
            r0 += 6 * nS
            RR = np.concatenate(RR); CC = np.concatenate(CC)
            from scipy.sparse import coo_matrix
            A = coo_matrix((np.ones(len(RR), np.int8), (RR, CC)), shape=(r0, n_par))
            A = csr_matrix(A)
            x0 = np.r_[np.c_[self.rv, self.tv].ravel(), np.zeros(3 * T)]
            xs = np.r_[np.tile([0.01, 0.01, 0.01, 0.002, 0.002, 0.004], F), np.full(3 * T, 0.002)]
            r = least_squares(fun, x0, jac_sparsity=A, loss='soft_l1', f_scale=2.0, x_scale=xs,
                              method='trf', tr_solver='lsmr', max_nfev=max_nfev, verbose=0)
            P, D = unpack(r.x)
            self.rv, self.tv = P[:, :3].copy(), P[:, 3:].copy()
            self.X[kid] = X0 + D
            res = r.fun[:2 * nO].reshape(-1, 2) * self.sig_feat
            e = np.linalg.norm(res, axis=1)
            self.log(f'    BA outer {o}: cost {r.cost:.1f}, feat med {np.median(e):.2f}px, '
                     f'edges {nE}, tracks {T}, obs {nO}')
        # per-frame feature error
        R = batch_rodrigues(self.rv)
        uv, _ = proj_many(Kf[ok_i], R[ok_i], self.tv[ok_i], s * self.X[kid][ok_k])
        e = np.linalg.norm(uv - uv_obs, axis=1)
        self.feat_err = []
        for i in range(F):
            ei = e[ok_i == i]
            inl = ei[ei < 4]
            self.feat_err.append(dict(median=float(np.median(ei)) if len(ei) else None,
                                      inlier_rms=float(np.sqrt(np.mean(inl ** 2))) if len(inl) else None,
                                      n=int(len(ei)), n_inlier=int(len(inl))))
        return self.feat_err
