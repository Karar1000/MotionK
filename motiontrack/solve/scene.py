"""Joint model-based tracking of rigid objects seen by one camera.

Unknowns
  per object : a pose per frame (object -> camera on scale*X), smooth by an acceleration prior
               (a discrete smoothing spline); an optional shape lattice shared by all frames;
               a 3D anchor per point track (rest space, slides on the surface)
  shared     : optional focal-length multiplier

Residuals (robust Cauchy, re-weighted, with a graduated schedule from loose to tight)
  tracks      pi(X_k) - u_kf                                 points from a learned point tracker
  silhouette  n.(pi(X_rim) - c), model->image + image->model  the outline
  creases     n.(pi(X_edge) - c)                              inner model edges vs image edges
  pins        pi(X_pin) - u_pin                               optional user clicks

Solve order
  1. outline-only fit (absolute pose where the outline decides it)
  2. sequential frame-to-frame tracking out from an anchor frame (tracks between neighbouring
     frames are accurate; this carries slide and spin through frames where the outline is blind)
  3. joint resection-intersection: pose LM per object, anchor re-triangulation, global step for
     shape + focal, crease matching, outlier pruning; robust scales tighten every iteration
"""
import os
import numpy as np
import cv2
import scipy.sparse as sp
from scipy.spatial import cKDTree

from ..camera import rodrigues, rvec_of
from ..segment import contour_samples, clean_outline
from ..model.shape import Lattice
from ..model.edges import sharp_edges, image_gradients, crease_samples, match_edges


def outline_raggedness(mask):
    """Perimeter of the mask's main outline / perimeter of its convex hull. A rigid part's clean outline is ~1.0-1.1;
    dust, smoke or particles stuck to the edge make it ragged (1.3-1.7 on ARC beat 3 while sanding)."""
    m = (np.asarray(mask) > 0).astype(np.uint8)
    cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not cs:
        return 9.0
    c = max(cs, key=cv2.contourArea)
    return float(cv2.arcLength(c, True) / max(cv2.arcLength(cv2.convexHull(c), True), 1e-6))


def orthonormal(R):
    """Nearest rotation (SVD). Products of rotations drift off SO(3) at rounding level and any
    extrapolation (R2 R1^T R2) amplifies it geometrically, so every stored pose is projected back."""
    U, _, Vt = np.linalg.svd(R)
    Q = U @ Vt
    if np.linalg.det(Q) < 0:
        U[:, -1] *= -1
        Q = U @ Vt
    return Q


def skew(v):
    S = np.zeros(v.shape[:-1] + (3, 3))
    S[..., 0, 1], S[..., 0, 2] = -v[..., 2], v[..., 1]
    S[..., 1, 0], S[..., 1, 2] = v[..., 2], -v[..., 0]
    S[..., 2, 0], S[..., 2, 1] = -v[..., 1], v[..., 0]
    return S


def proj_jac(K, Xc):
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



_POOL = None


def _frame_pool():
    """Shared thread pool for per-frame work (MOTIONK_THREADS=1 turns it off)."""
    global _POOL
    n = int(os.environ.get('MOTIONK_THREADS', 0) or 0) or min(16, os.cpu_count() or 1)
    if n <= 1:
        return None
    if _POOL is None or _POOL._max_workers != n:
        from concurrent.futures import ThreadPoolExecutor
        _POOL = ThreadPoolExecutor(n)
    return _POOL

class Term:
    """A set of correspondences for one object at one frame.
    kind 'pt': residual uv - obs (2 per point); kind 'line': n.(uv - c) (1 per point)."""
    __slots__ = ('kind', 'X', 'li', 'lw', 'obs', 'n', 'w', 'sigma', 'tag')

    def __init__(self, kind, X, li, lw, obs, n, w, sigma, tag):
        self.kind, self.X, self.li, self.lw, self.obs, self.n = kind, X, li, lw, obs, n
        self.w, self.sigma, self.tag = w, sigma, tag


class Obj:
    def __init__(self, mesh, masks, R, t, tracks=None, conf=None, seeds=None, pins=None,
                 lattice_dims=None, sil_step=3):
        self.mesh = mesh
        self.name = mesh.name
        self.s = mesh.scale
        self.F = len(R)
        self.R = np.array(R, float)
        self.t = np.array(t, float)
        self.V0 = mesh.V_rest.copy()
        self.c = self.V0.mean(0)
        self.lat = Lattice(self.V0, lattice_dims) if lattice_dims else None
        if self.lat is not None:
            self.vli, self.vlw = self.lat.weights(self.V0)
        self.H_img, self.W_img = masks.shape[1:]
        masks = np.stack([clean_outline(m) for m in masks])          # dust fringe off the outline evidence
        self.img_ct = [contour_samples(m, step=sil_step) for m in masks]
        self.rag = np.array([outline_raggedness(m) for m in masks])   # 1.0 = clean outline; dust/smoke -> >1.2
        self.trees = [cKDTree(P) if len(P) > 10 else None for P, _ in self.img_ct]
        if tracks is not None and len(tracks):
            self.T = np.asarray(tracks, float)
            self.Cf = np.nan_to_num(np.asarray(conf, float))
            self.q = np.asarray(seeds, int)
        else:
            self.T = np.zeros((0, self.F, 2)); self.Cf = np.zeros((0, self.F)); self.q = np.zeros(0, int)
        self.alive = np.ones(len(self.T), bool)
        self.X = None; self.X0 = None; self.Xn = None
        self.pins = pins or []
        self.sil = [None] * self.F
        self.edge = [None] * self.F

    # --------------------------------------------------------------- geometry
    def lw(self, X):
        if self.lat is None:
            return None, None
        return self.lat.weights(X)

    def deform(self, X, li, lw, D=None):
        if self.lat is None or li is None:
            return X
        return X + self.lat.displace(li, lw, D)

    def refresh_mesh(self):
        if self.lat is not None:
            self.mesh.set_deformed(self.V0 + self.lat.displace(self.vli, self.vlw))

    def centroid(self, R, t):
        return self.s * R @ self.c + t


class Scene:
    def __init__(self, objs, K0, gray=None, focal=False, log=print,
                 sig_rot=0.003, sig_pos=0.0005, sig_normal=0.004, sig_focal=0.25,
                 lattice_sig_smooth=0.002, lattice_sig_mag=0.006,
                 w_sil=1.0, w_edge=0.5, max_tracks_global=3000, seed=0, refine_outline=0.0, edge_pick='nearest', edge_snap=True):
        self.objs = objs
        self.K0 = np.asarray(K0, float)
        self.m = 1.0
        self.focal = focal
        self.gray = gray
        self.log = log
        self.F = objs[0].F
        self.sig_rot, self.sig_pos, self.sig_normal, self.sig_focal = sig_rot, sig_pos, sig_normal, sig_focal
        self.lat_sig = (lattice_sig_smooth, lattice_sig_mag)
        self.w_sil, self.w_edge = w_sil, w_edge
        self.sig_track, self.sig_sil, self.sig_edge = 1.5, 1.5, 1.5
        self.gate = 30.0
        self.edge_search = 6.0
        self.edge_pick = edge_pick       # 'nearest' (multi-hypothesis, see match_edges) or 'strongest' (old)
        self.edge_snap = edge_snap       # snap crease samples onto the mesh's true sharp edges
        self.max_tracks_global = max_tracks_global
        self.rng = np.random.default_rng(seed)
        self.history = []
        if gray is not None and refine_outline > 0:
            for ob in objs:
                self.refine_contours(ob, refine_outline)
        self.seq_sig_rot, self.seq_sig_pos = 0.002, 0.003
        self.seq_fresh = False     # per-frame step scale in sequential init

    def refine_contours(self, ob, search=2.0, step=0.25):
        """Move each mask-contour sample to the sub-pixel image edge along its normal.
        A keyed mask sits wherever its threshold puts it (typically ~1 px fat or thin), and for a thin
        part seen face-on a 1 px width bias equals about a degree of spin. The image gradient peak
        is threshold-free."""
        nmoved = 0; ntot = 0
        for f in range(ob.F):
            P, Nn = ob.img_ct[f]
            if len(P) < 5:
                continue
            g = cv2.GaussianBlur(self.gray[f].astype(np.float32), (0, 0), 0.8)
            gx = cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3) / 8.0
            gy = cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3) / 8.0
            ks = np.arange(-search, search + 1e-9, step)
            X = (P[:, None, 0] + ks[None] * Nn[:, None, 0]).astype(np.float32)
            Y = (P[:, None, 1] + ks[None] * Nn[:, None, 1]).astype(np.float32)
            Gx = cv2.remap(gx, X, Y, cv2.INTER_LINEAR); Gy = cv2.remap(gy, X, Y, cv2.INTER_LINEAR)
            a = np.abs(Gx * Nn[:, None, 0] + Gy * Nn[:, None, 1])
            j = np.argmax(a, 1)
            m = np.arange(len(P))
            ok = (j > 0) & (j < len(ks) - 1) & (a[m, j] > 2.0)
            jj = np.clip(j, 1, len(ks) - 2)
            a0, a1, a2 = a[m, jj - 1], a[m, jj], a[m, jj + 1]
            den = a0 - 2 * a1 + a2
            off = np.clip(np.where(np.abs(den) > 1e-9, 0.5 * (a0 - a2) / den, 0.0), -0.5, 0.5)
            k = ks[jj] + off * step
            P2 = P.copy()
            P2[ok] = P[ok] + k[ok, None] * Nn[ok]
            ob.img_ct[f] = (P2, Nn)
            ob.trees[f] = cKDTree(P2) if len(P2) > 10 else None
            nmoved += int(ok.sum()); ntot += len(P)
        self.log(f'    outline refined to image edges: {nmoved}/{ntot} samples')

    # ------------------------------------------------------------------ camera
    @property
    def K(self):
        K = self.K0.copy()
        K[:, 0, 0] *= self.m
        K[:, 1, 1] *= self.m
        return K

    def Km(self, f, m=None):
        K = self.K0[f].copy()
        mm = self.m if m is None else m
        K[0, 0] *= mm; K[1, 1] *= mm
        return K

    # ------------------------------------------------------------------ correspondences
    def lift(self, ob, idx=None):
        """Ray-cast tracks at their query frame (current pose, current shape) -> rest anchors."""
        N = len(ob.T)
        if ob.X is None:
            ob.X = np.full((N, 3), np.nan); ob.Xn = np.full((N, 3), np.nan)
        idx = np.arange(N) if idx is None else idx
        for q in np.unique(ob.q[idx]):
            sel = idx[ob.q[idx] == q]
            uv = ob.T[sel, q]
            ok = np.isfinite(uv[:, 0])
            sel, uv = sel[ok], uv[ok]
            if not len(sel):
                continue
            Xd, Nd, Xr, Nr = ob.mesh.raycast(self.Km(q), rvec_of(ob.R[q]), ob.t[q], uv, rest=True)
            hit = np.isfinite(Xr[:, 0])
            # orient rest normals towards the camera at the query frame
            Xc = ob.s * np.nan_to_num(Xd) @ ob.R[q].T + ob.t[q]
            nc = np.nan_to_num(Nr) @ ob.R[q].T
            flip = (nc * Xc).sum(1) > 0
            Nr[flip] *= -1
            ob.X[sel] = Xr; ob.Xn[sel] = Nr
            ob.alive[sel[~hit]] = False
        ob.X0 = ob.X.copy()

    def track_term(self, ob, f, R=None, t=None, sigma=None):
        R = ob.R[f] if R is None else R
        t = ob.t[f] if t is None else t
        if ob.X is None or not ob.alive.any():
            return None
        idx = np.where(ob.alive & np.isfinite(ob.T[:, f, 0]) & (ob.Cf[:, f] > 0))[0]
        if not len(idx):
            return None
        X = ob.X[idx]
        li, lw = ob.lw(X)
        Xd = ob.deform(X, li, lw)
        Xc = ob.s * Xd @ R.T + t
        nc = ob.Xn[idx] @ R.T
        front = (nc * Xc).sum(1) < 0
        idx = idx[front]
        if not len(idx):
            return None
        sl = lambda a: None if a is None else a[front]
        return Term('pt', X[front], sl(li), sl(lw), ob.T[idx, f], None, ob.Cf[idx, f],
                    self.sig_track if sigma is None else sigma, idx)

    def update_sil(self, ob, frames=None):
        if getattr(self, 'region', False) and getattr(self, 'rgb', None) is not None:
            return self.update_region(ob, frames)
        W, H = ob.W_img, ob.H_img
        cap = 700
        for f in (range(ob.F) if frames is None else frames):
            tree = ob.trees[f]
            if tree is None:
                ob.sil[f] = None
                continue
            P, Nn = ob.img_ct[f]
            vi, uv = ob.mesh.rim(self.Km(f), rvec_of(ob.R[f]), ob.t[f], W, H)
            inb = (uv[:, 0] > 4) & (uv[:, 0] < W - 5) & (uv[:, 1] > 4) & (uv[:, 1] < H - 5)
            vi, uv = vi[inb], uv[inb]
            if len(vi) < 10:
                ob.sil[f] = None
                continue
            if len(vi) > 4 * cap:
                k = self.rng.choice(len(vi), 4 * cap, replace=False)
                vi, uv = vi[k], uv[k]
            d, j = tree.query(uv)
            a = np.where(d < self.gate)[0]
            if len(a) > cap:
                a = self.rng.choice(a, cap, replace=False)
            rt = cKDTree(uv)
            d2, i2 = rt.query(P)
            b = np.where(d2 < self.gate)[0]
            if len(b) > cap:
                b = self.rng.choice(b, cap, replace=False)
            v = np.r_[vi[a], vi[i2[b]]]
            c = np.r_[P[j[a]], P[b]]
            n = np.r_[Nn[j[a]], Nn[b]]
            li = ob.vli[v] if ob.lat is not None else None
            lw = ob.vlw[v] if ob.lat is not None else None
            ob.sil[f] = Term('line', ob.V0[v], li, lw, c, n, np.full(len(v), self.w_sil), self.sig_sil, 'sil')

    def update_region(self, ob, frames=None, L=10, slope=1.0, cap=700, bins=16):
        """Region-based outline evidence (SRT3D / ICG style, Stoiber et al.): instead of a binary mask edge, look along
        short 'correspondence lines' crossing the model's projected outline, score each pixel with foreground/background
        colour posteriors learned from THIS frame around the current pose, and find where a smooth step best explains
        them. Dust, smoke or soft edges give mixed posteriors, which widen the estimate (lower weight) instead of
        pushing the edge outward like a thresholded mask does."""
        W, H = ob.W_img, ob.H_img
        sgrid = np.arange(-L, L + 1, dtype=float)
        dgrid = np.arange(-L + 2, L - 2 + 1e-6, 0.25)
        hk = 0.5 - 0.5 * np.tanh((sgrid[None, :] - dgrid[:, None]) / (2 * slope))       # (D, S) fg prob of a step at d
        k5 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11))
        k40 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (61, 61))
        for f in (range(ob.F) if frames is None else frames):
            K = self.Km(f); rv = rvec_of(ob.R[f])
            vi, uv = ob.mesh.rim(K, rv, ob.t[f], W, H)
            inb = (uv[:, 0] > L + 2) & (uv[:, 0] < W - L - 3) & (uv[:, 1] > L + 2) & (uv[:, 1] < H - L - 3)
            vi, uv = vi[inb], uv[inb]
            if len(vi) < 10:
                ob.sil[f] = None
                continue
            if len(vi) > cap:
                k = self.rng.choice(len(vi), cap, replace=False); vi, uv = vi[k], uv[k]
            m = ob.mesh.mask(K, rv, ob.t[f], W, H)
            mb = cv2.GaussianBlur(m.astype(np.float32) / 255.0, (0, 0), 1.5)
            gx = cv2.Sobel(mb, cv2.CV_32F, 1, 0, ksize=3); gy = cv2.Sobel(mb, cv2.CV_32F, 0, 1, ksize=3)
            ui = np.clip(np.round(uv).astype(int), 0, [W - 1, H - 1])
            n = -np.c_[gx[ui[:, 1], ui[:, 0]], gy[ui[:, 1], ui[:, 0]]]
            nn = np.linalg.norm(n, axis=1); ok = nn > 1e-3
            vi, uv, n = vi[ok], uv[ok], n[ok] / nn[ok, None]
            # colour models from this frame around the current pose (fg inside, bg in a band outside)
            img = self.rgb[f]
            q = ((img[..., 0].astype(np.int32) * bins // 256) * bins + img[..., 1].astype(np.int32) * bins // 256) * bins \
                + img[..., 2].astype(np.int32) * bins // 256
            fg = cv2.erode(m, k5) > 0
            bg = (cv2.dilate(m, k40) > 0) & ~(cv2.dilate(m, k5) > 0)
            Pf = np.bincount(q[fg], minlength=bins ** 3) + 1.0; Pf /= Pf.sum()
            Pb = np.bincount(q[bg], minlength=bins ** 3) + 1.0; Pb /= Pb.sum()
            post = Pf / (Pf + Pb)
            pts = uv[:, None, :] + sgrid[None, :, None] * n[:, None, :]
            pi = np.clip(np.round(pts).astype(int), 0, [W - 1, H - 1])
            pf = np.clip(post[q[pi[..., 1], pi[..., 0]]], 0.02, 0.98)                       # (N, S)
            # log-likelihood of each step position d, per line
            LL = np.log(hk[None] * pf[:, None, :] + (1 - hk[None]) * (1 - pf[:, None, :])).sum(-1)   # (N, D)
            LL -= LL.max(1, keepdims=True); p = np.exp(LL); p /= p.sum(1, keepdims=True)
            dm = (p * dgrid).sum(1); dv = (p * (dgrid - dm[:, None]) ** 2).sum(1)
            good = (np.abs(dm) < L - 3) & (dv < 4.0)
            if good.sum() < 10:
                ob.sil[f] = None
                continue
            vi, uv, n, dm, dv = vi[good], uv[good], n[good], dm[good], dv[good]
            if not hasattr(ob, 'reg_diag'):
                ob.reg_diag = {}
            ob.reg_diag[f] = (float(np.median(dm)), float(np.median(np.abs(dm))), float(np.median(np.sqrt(dv))), int(len(dm)))
            c = uv + dm[:, None] * n
            li = ob.vli[vi] if ob.lat is not None else None
            lw = ob.vlw[vi] if ob.lat is not None else None
            ob.sil[f] = Term('line', ob.V0[vi], li, lw, c, n, self.w_sil / (1.0 + dv / 0.5), self.sig_sil, 'sil')

    def update_edges(self, ob, frames=None):
        if self.gray is None:
            return
        W, H = ob.W_img, ob.H_img
        frs = list(range(ob.F) if frames is None else frames)
        # model-side crease samples per frame are independent (ray casts + rasters): compute them in parallel
        # threads; everything that draws random numbers stays in the original sequential order below
        samp = lambda f: crease_samples(ob.mesh, self.Km(f), rvec_of(ob.R[f]), ob.t[f], W, H, snap=self.edge_snap)
        sharp_edges(ob.mesh, 25.0)                       # build the shared crease cache once, before the threads
        # Embree is thread-safe; trimesh's pure-Python/rtree fallback (libspatialindex) segfaults under threads.
        ray_thread_safe = 'embree' in type(ob.mesh.tm.ray).__module__.lower()
        pool = _frame_pool() if ray_thread_safe else None
        pre = list(pool.map(samp, frs)) if pool and len(frs) > 1 else [samp(f) for f in frs]
        for f, (Xr, d2) in zip(frs, pre):
            if len(Xr) < 5:
                ob.edge[f] = None
                continue
            if len(Xr) > 1500:
                k = self.rng.choice(len(Xr), 1500, replace=False)
                Xr, d2 = Xr[k], d2[k]
            li, lw = ob.lw(Xr)
            Xd = ob.deform(Xr, li, lw)
            Xc = ob.s * Xd @ ob.R[f].T + ob.t[f]
            uv, _ = proj_jac(self.Km(f), Xc)
            gx, gy = image_gradients(self.gray[f])
            c, ok = match_edges(uv, d2, gx, gy, search=self.edge_search, min_mag=4.0, pick=self.edge_pick)
            if ok.sum() < 5:
                ob.edge[f] = None
                continue
            sl = lambda a: None if a is None else a[ok]
            ob.edge[f] = Term('line', Xr[ok], sl(li), sl(lw), c[ok], d2[ok], np.full(ok.sum(), self.w_edge),
                              self.sig_edge, 'edge')

    def pin_terms(self, ob, f):
        out = []
        for p in ob.pins:
            if p['frame'] != f:
                continue
            X = np.asarray(p['X'], float)[None]
            li, lw = ob.lw(X)
            out.append(Term('pt', X, li, lw, np.asarray(p['uv'], float)[None], None,
                            np.array([10.0]), p.get('sigma', 1.0), 'pin'))
        return out

    def terms(self, ob, f, R=None, t=None):
        out = []
        tt = self.track_term(ob, f, R, t)
        if tt is not None:
            out.append(tt)
        for extra in (ob.sil[f], ob.edge[f]):
            if extra is not None:
                out.append(extra)
        out += self.pin_terms(ob, f)
        return out

    # ------------------------------------------------------------------ evaluation
    def eval_term(self, ob, f, T, R, t, m=None, D=None, need=()):
        """Robust cost of a term, plus optional Jacobian pieces:
        'pose' -> (H6, g6); 'glob' -> per-row arrays for the shape/focal step."""
        K = self.Km(f, m)
        Xd = ob.deform(T.X, T.li, T.lw, D)
        Xc = ob.s * Xd @ R.T + t
        ok = Xc[:, 2] > 1e-6
        uv, Ju = proj_jac(K, np.where(ok[:, None], Xc, [0, 0, 1]))
        if T.kind == 'pt':
            r = uv - T.obs
            e = np.linalg.norm(r, axis=1)
        else:
            r = ((uv - T.obs) * T.n).sum(1)
            e = np.abs(r)
        s2 = (e / T.sigma) ** 2
        wc = T.w * ok
        cost = float((wc * np.log1p(s2)).sum())
        out = {'cost': cost, 'e': e}
        if not need:
            return out
        wi = wc / (1 + s2) / T.sigma ** 2
        p = ob.centroid(R, t)
        if 'pose' in need:
            # d uv / d(rot, trans) = Ju @ [-[Xc-p]x | I]; row-wise  Ju_a @ -[d]x = d x Ju_a  (no (n,3,6) temporaries)
            J = np.empty((len(Xc), 2, 6))
            J[:, :, :3] = np.cross((Xc - p)[:, None, :], Ju)
            J[:, :, 3:] = Ju
            if T.kind == 'pt':
                Jf = J.reshape(-1, 6); wf = np.repeat(wi, 2)
                out['H'] = (Jf * wf[:, None]).T @ Jf                 # BLAS instead of a 3-operand einsum
                out['g'] = Jf.T @ (wf * r.reshape(-1))
            else:
                Jl = T.n[:, 0, None] * J[:, 0] + T.n[:, 1, None] * J[:, 1]
                out['H'] = (Jl * wi[:, None]).T @ Jl
                out['g'] = Jl.T @ (wi * r)
        if 'glob' in need:
            JX = Ju @ (ob.s * R)                          # (n,2,3) d uv / d X_object
            mm = self.m if m is None else m
            Jm = (uv - [K[0, 2], K[1, 2]]) / mm           # (n,2)  d uv / d m
            if T.kind == 'pt':
                out['rows'] = (JX.reshape(-1, 3), Jm.reshape(-1), r.reshape(-1), np.repeat(wi, 2),
                               None if T.li is None else np.repeat(T.li, 2, 0),
                               None if T.lw is None else np.repeat(T.lw, 2, 0))
            else:
                out['rows'] = (np.einsum('na,nai->ni', T.n, JX), (T.n * Jm).sum(1), r, wi, T.li, T.lw)
        return out

    def pose_prior(self, ob, R, t, H=None, g=None):
        F = ob.F
        cost = 0.0
        p = np.einsum('fij,j->fi', ob.s * R, ob.c) + t
        wr, wt = 1.0 / self.sig_rot ** 2, 1.0 / self.sig_pos ** 2
        co = ((1, 1.0), (0, -2.0), (-1, 1.0))
        for f in range(1, F - 1):
            er = rvec_of(R[f + 1] @ R[f].T) - rvec_of(R[f] @ R[f - 1].T)
            ep = p[f + 1] - 2 * p[f] + p[f - 1]
            cost += wr * er @ er + wt * ep @ ep
            if H is not None:
                for da, ca in co:
                    a = f + da
                    g[6 * a:6 * a + 3] += wr * ca * er
                    g[6 * a + 3:6 * a + 6] += wt * ca * ep
                    for db, cb in co:
                        b = f + db
                        H[6 * a:6 * a + 3, 6 * b:6 * b + 3] += wr * ca * cb * np.eye(3)
                        H[6 * a + 3:6 * a + 6, 6 * b + 3:6 * b + 6] += wt * ca * cb * np.eye(3)
        return cost

    def frame_w(self, ob):
        W = getattr(self, '_W', {}).get(ob.name)
        return np.ones(ob.F) if W is None else W

    def obj_cost(self, ob, R, t, terms_by_frame, m=None, D=None):
        c = 0.0
        W = self.frame_w(ob)
        for f in range(ob.F):
            for T in terms_by_frame[f]:
                c += W[f] * self.eval_term(ob, f, T, R[f], t[f], m, D)['cost']
        return c + self.pose_prior(ob, R, t)

    @staticmethod
    def _apply(ob, R, t, dx):
        R = R.copy(); t = t.copy()
        for f in range(len(R)):
            w, d = dx[6 * f:6 * f + 3], dx[6 * f + 3:6 * f + 6]
            p = ob.s * R[f] @ ob.c + t[f]
            Rn = orthonormal(rodrigues(w) @ R[f])
            R[f] = Rn
            t[f] = p + d - ob.s * Rn @ ob.c
        return R, t

    # ------------------------------------------------------------------ pose step
    def pose_lm(self, ob, iters=4, lam=1e-3):
        F = ob.F
        # anchors fixed during the step; track visibility re-evaluated at the start
        TB = [self.terms(ob, f) for f in range(F)]
        cur = self.obj_cost(ob, ob.R, ob.t, TB)
        for it in range(iters):
            H = np.zeros((6 * F, 6 * F)); g = np.zeros(6 * F)
            W = self.frame_w(ob)
            for f in range(F):
                for T in TB[f]:
                    o = self.eval_term(ob, f, T, ob.R[f], ob.t[f], need=('pose',))
                    H[6 * f:6 * f + 6, 6 * f:6 * f + 6] += W[f] * o['H']
                    g[6 * f:6 * f + 6] += W[f] * o['g']
            self.pose_prior(ob, ob.R, ob.t, H, g)
            B6 = getattr(self, '_B', {}).get(ob.name)
            if B6 is not None:                       # continuous-time: increments live on the spline's control points
                H, g = B6.T @ H @ B6, B6.T @ g
            D = np.diag(H).copy() + 1e-9
            accepted = False
            for _ in range(8):
                dx = -np.linalg.solve(H + lam * np.diag(D), g)
                if B6 is not None:
                    dx = B6 @ dx
                Rn, tn = self._apply(ob, ob.R, ob.t, dx)
                new = self.obj_cost(ob, Rn, tn, TB)
                if new < cur:
                    ob.R, ob.t, cur = Rn, tn, new
                    lam = max(lam / 3, 1e-7)
                    accepted = True
                    break
                lam *= 5
            if not accepted or np.abs(dx).max() < 1e-7:
                break
        return cur

    # ------------------------------------------------------------------ anchors
    def intersect(self, ob, iters=2):
        idx = np.where(ob.alive)[0]
        if not len(idx):
            return
        wp = (ob.s / self.sig_normal) ** 2
        for _ in range(iters):
            H = np.zeros((len(idx), 3, 3)); g = np.zeros((len(idx), 3))
            li, lw = ob.lw(ob.X[idx])
            Xd = ob.deform(ob.X[idx], li, lw)
            for f in range(ob.F):
                v = np.isfinite(ob.T[idx, f, 0]) & (ob.Cf[idx, f] > 0)
                if not v.any():
                    continue
                Xc = ob.s * Xd[v] @ ob.R[f].T + ob.t[f]
                nc = ob.Xn[idx[v]] @ ob.R[f].T
                front = (nc * Xc).sum(1) < 0
                vv = np.where(v)[0][front]
                if not len(vv):
                    continue
                Xc = Xc[front]
                uv, Ju = proj_jac(self.Km(f), Xc)
                r = uv - ob.T[idx[vv], f]
                e = np.linalg.norm(r, axis=1)
                w = ob.Cf[idx[vv], f] / (1 + (e / self.sig_track) ** 2) / self.sig_track ** 2
                J = Ju @ (ob.s * ob.R[f])
                H[vv] += np.einsum('nai,n,naj->nij', J, w, J)
                g[vv] += np.einsum('nai,n,na->ni', J, w, r)
            nn = ob.Xn[idx]
            d = ((ob.X[idx] - ob.X0[idx]) * nn).sum(1)
            H += wp * nn[:, :, None] * nn[:, None, :] + 1e-6 * wp * np.eye(3)
            g += wp * d[:, None] * nn
            ob.X[idx] -= np.linalg.solve(H, g[..., None])[..., 0]

    def prune(self, ob, abs_thr, rel=3.0, min_obs=4):
        idx = np.where(ob.alive)[0]
        if not len(idx):
            return 0
        sums = [[] for _ in idx]
        pos = np.full(len(ob.T), -1); pos[idx] = np.arange(len(idx))
        for f in range(ob.F):
            T = self.track_term(ob, f)
            if T is None:
                continue
            e = self.eval_term(ob, f, T, ob.R[f], ob.t[f])['e']
            for k, ee in zip(pos[T.tag], e):
                sums[k].append(ee)
        med = np.array([np.median(e) if len(e) >= min_obs else np.inf for e in sums])
        fin = med[np.isfinite(med)]
        thr = max(abs_thr, rel * float(np.median(fin))) if len(fin) else np.inf
        bad = med > thr
        ob.alive[idx[bad]] = False
        return int(bad.sum())

    # ------------------------------------------------------------------ global step (shape + focal)
    def global_lm(self, iters=3, lam=1e-3, shape=True, focal=None):
        focal = self.focal if focal is None else focal
        blocks, off = [], 0
        for ob in self.objs:
            if shape and ob.lat is not None:
                blocks.append((ob, off)); off += 3 * ob.lat.n
        mcol = off if focal else None
        n = off + (1 if focal else 0)
        if n == 0:
            return
        TBs = []
        for ob in self.objs:
            TB = []
            for f in range(ob.F):
                ts = []
                for T in self.terms(ob, f):
                    if T.tag is not None and not isinstance(T.tag, str) and len(T.X) > self.max_tracks_global // 10:
                        k = self.rng.choice(len(T.X), self.max_tracks_global // 10, replace=False)
                        T = Term(T.kind, T.X[k], None if T.li is None else T.li[k], None if T.lw is None else T.lw[k],
                                 T.obs[k], None if T.n is None else T.n[k], T.w[k], T.sigma, T.tag[k])
                    ts.append(T)
                TB.append(ts)
            TBs.append(TB)

        def total(m, Ds):
            c = 0.0
            for ob, TB in zip(self.objs, TBs):
                D = Ds.get(ob.name)
                for f in range(ob.F):
                    for T in TB[f]:
                        c += self.eval_term(ob, f, T, ob.R[f], ob.t[f], m, D)['cost']
                if D is not None:
                    A, b = ob.lat.prior_system(*self.lat_sig)
                    dv = (D - ob.lat.D).ravel()
                    c += float(np.sum((A @ dv + b) ** 2))
            if focal:
                c += ((m - 1.0) / self.sig_focal) ** 2
            return c

        Ds = {ob.name: ob.lat.D.copy() for ob, _ in blocks}
        cur = total(self.m, Ds)
        for it in range(iters):
            rows_i, cols_i, vals, rr, ww = [], [], [], [], []
            r0 = 0
            for ob, TB in zip(self.objs, TBs):
                boff = next((o for b, o in blocks if b is ob), None)
                for f in range(ob.F):
                    for T in TB[f]:
                        o = self.eval_term(ob, f, T, ob.R[f], ob.t[f], need=('glob',))
                        JX, Jm, r, wi, li, lw = o['rows']
                        nr = len(r)
                        ridx = np.arange(r0, r0 + nr)
                        if boff is not None and li is not None:
                            for k in range(li.shape[1]):
                                for ax in range(3):
                                    rows_i.append(ridx)
                                    cols_i.append(boff + 3 * li[:, k] + ax)
                                    vals.append(JX[:, ax] * lw[:, k])
                        if mcol is not None:
                            rows_i.append(ridx); cols_i.append(np.full(nr, mcol)); vals.append(Jm)
                        rr.append(r); ww.append(wi)
                        r0 += nr
            if r0 == 0:
                return
            J = sp.csr_matrix((np.concatenate(vals), (np.concatenate(rows_i), np.concatenate(cols_i))), shape=(r0, n))
            r = np.concatenate(rr); w = np.concatenate(ww)
            Jw = J.multiply(w[:, None]).tocsr()
            H = (J.T @ Jw).toarray()
            g = J.T @ (w * r)
            for ob, boff in blocks:
                A, b = ob.lat.prior_system(*self.lat_sig)
                H[boff:boff + A.shape[1], boff:boff + A.shape[1]] += A.T @ A
                g[boff:boff + A.shape[1]] += A.T @ b
            if focal:
                H[mcol, mcol] += 1.0 / self.sig_focal ** 2
                g[mcol] += (self.m - 1.0) / self.sig_focal ** 2
            Dg = np.diag(H).copy() + 1e-12
            accepted = False
            for _ in range(8):
                dx = -np.linalg.solve(H + lam * np.diag(Dg), g)
                Dn = {ob.name: ob.lat.D + dx[boff:boff + 3 * ob.lat.n].reshape(-1, 3) for ob, boff in blocks}
                mn = self.m + (dx[mcol] if focal else 0.0)
                new = total(mn, Dn)
                if new < cur:
                    for ob, boff in blocks:
                        ob.lat.D = Dn[ob.name]
                    self.m = mn
                    cur = new
                    lam = max(lam / 3, 1e-8)
                    accepted = True
                    break
                lam *= 5
            if not accepted:
                break
        for ob, _ in blocks:
            ob.refresh_mesh()

    # ------------------------------------------------------------------ sequential init
    def single_frame_fit(self, ob, f, terms, R, t, iters=8, lam=1e-3, prior=None):
        def cost(R_, t_):
            c = sum(self.eval_term(ob, f, T, R_, t_)['cost'] for T in terms)
            if prior is not None:
                Rp, pp, wr, wt = prior
                er = rvec_of(R_ @ Rp.T); ep = ob.centroid(R_, t_) - pp
                c += wr * er @ er + wt * ep @ ep
            return c
        cur = cost(R, t)
        for it in range(iters):
            H = np.zeros((6, 6)); g = np.zeros(6)
            for T in terms:
                o = self.eval_term(ob, f, T, R, t, need=('pose',))
                H += o['H']; g += o['g']
            if prior is not None:
                Rp, pp, wr, wt = prior
                er = rvec_of(R @ Rp.T); ep = ob.centroid(R, t) - pp
                H[:3, :3] += wr * np.eye(3); g[:3] += wr * er
                H[3:, 3:] += wt * np.eye(3); g[3:] += wt * ep
            D = np.diag(H).copy() + 1e-9
            ok = False
            for _ in range(8):
                dx = -np.linalg.solve(H + lam * np.diag(D), g)
                Rn, tn = self._apply(ob, R[None], t[None], dx)
                Rn, tn = Rn[0], tn[0]
                c = cost(Rn, tn)
                if c < cur:
                    R, t, cur = Rn, tn, c
                    lam = max(lam / 3, 1e-7); ok = True
                    break
                lam *= 5
            if not ok or np.abs(dx).max() < 1e-8:
                break
        return R, t

    def lift_at(self, ob, k, conf_min=0.3, max_pts=4000, only=None):
        """Ray-cast the tracks seen at frame k (pose at k) -> fixed rest-space model points."""
        idx = np.where(np.isfinite(ob.T[:, k, 0]) & (ob.Cf[:, k] > conf_min))[0]
        if only is not None:
            idx = np.intersect1d(idx, only)
        if len(idx) > max_pts:
            idx = np.sort(self.rng.choice(idx, max_pts, replace=False))
        if not len(idx):
            return np.zeros((0, 3)), idx
        Xd, Nd, Xr, Nr = ob.mesh.raycast(self.Km(k), rvec_of(ob.R[k]), ob.t[k], ob.T[idx, k], rest=True)
        ok = np.isfinite(Xr[:, 0])
        return Xr[ok], idx[ok]

    def prior_cost(self, ob, R, t, prior):
        if prior is None:
            return 0.0
        Rp, pp, wr, wt = prior
        er = rvec_of(R @ Rp.T); ep = ob.centroid(R, t) - pp
        return float(wr * er @ er + wt * ep @ ep)

    def multistart_fit(self, ob, g, pts, R, t, prior, gnc=(8.0, 4.0, 2.0), deg=(1.5, 3.0), ndir=4, keep=3):
        """Single-frame fit that escapes the mirror-tilt ambiguity of near-planar surfaces seen through
        a long lens: the cost has two (or more) minima well under a degree apart whose costs differ by
        a few percent. Starts are spread along the `ndir` weakest directions of the track Hessian; the
        best few coarse minima are refined with tracks + outline, and the lowest total cost INCLUDING
        the continuity prior wins (the true branch is the continuous one)."""
        mk = lambda sg: [Term('pt', pts[0], pts[1], pts[2], pts[3], None, pts[4], sg, None)] if pts else []
        starts = [(R, t)]
        if pts is not None:
            o = self.eval_term(ob, g, mk(gnc[0])[0], R, t, need=('pose',))
            if np.isfinite(o['H']).all():
                ev, V = np.linalg.eigh(o['H'])
                for k in range(ndir):
                    v = V[:, k]
                    nr = np.linalg.norm(v[:3])
                    scale = np.radians(1.0) / nr if nr > 0.05 else 0.004 / max(np.linalg.norm(v[3:]), 1e-9)
                    for d in deg:
                        for sgn in (1, -1):
                            Rn, tn = self._apply(ob, R[None], t[None], sgn * v * scale * d)
                            starts.append((Rn[0], tn[0]))
        coarse = []
        for R0, t0 in starts:
            Rc, tc = self.single_frame_fit(ob, g, mk(gnc[0]), R0, t0, prior=prior)
            c = sum(self.eval_term(ob, g, T, Rc, tc)['cost'] for T in mk(gnc[0])) + self.prior_cost(ob, Rc, tc, prior)
            dup = [n for n, (_, Rq, tq) in enumerate(coarse)
                   if np.linalg.norm(rvec_of(Rc @ Rq.T)) < np.radians(0.05)
                   and np.linalg.norm(ob.centroid(Rc, tc) - ob.centroid(Rq, tq)) < 0.0005]
            if not dup:
                coarse.append((c, Rc, tc))
        coarse.sort(key=lambda x: x[0])
        if getattr(self, 'debug_ms', None) is not None:
            self.debug_ms(g, starts, coarse)
        best = None
        for c0, Rc, tc in coarse[:keep]:
            for sg in gnc[1:-1]:
                Rc, tc = self.single_frame_fit(ob, g, mk(sg), Rc, tc, prior=prior)
            ob.R[g], ob.t[g] = Rc, tc
            self.update_sil(ob, [g])
            terms = mk(gnc[-1]) + ([ob.sil[g]] if ob.sil[g] is not None else [])
            Rc, tc = self.single_frame_fit(ob, g, terms, Rc, tc, prior=prior)
            c = sum(self.eval_term(ob, g, T, Rc, tc)['cost'] for T in terms) + self.prior_cost(ob, Rc, tc, prior)
            if best is None or c < best[0]:
                best = (c, Rc, tc, ob.sil[g])
        _, R, t, ob.sil[g] = best
        self.n_minima = len(coarse)
        return R, t

    def sequential(self, ob, anchor, conf_min=0.3, max_pts=4000, rekey_frac=0.5, log_every=0,
                   gnc=(8.0, 4.0, 2.0)):
        """Keyframe model-based tracking out from the anchor frame.
        Track points are lifted onto the model once, at a keyframe, and every following frame is fitted
        against those fixed model points (no frame-to-frame re-lifting, so no compounding drift).
        Tracks that START at a frame (their query frame) are lifted when the sweep reaches it.
        Each frame: coarse-to-fine robust scale (wide basin), outline added after the track fit,
        weak pull towards the previous pose (damps the weakly observed depth/tilt direction)."""
        F = ob.F
        for direction in (1, -1):
            key = anchor
            Xk, ik = self.lift_at(ob, key, conf_min, max_pts)
            prev, pprev = anchor, None
            g = anchor + direction
            while 0 <= g < F:
                if pprev is not None:
                    w = rvec_of(ob.R[prev] @ ob.R[pprev].T)
                    nw = np.linalg.norm(w)
                    if nw > np.radians(3):
                        w = w * np.radians(3) / nw
                    Rp = orthonormal(rodrigues(w) @ ob.R[prev])
                    v = ob.centroid(ob.R[prev], ob.t[prev]) - ob.centroid(ob.R[pprev], ob.t[pprev])
                    nv = np.linalg.norm(v)
                    if nv > 0.02:
                        v *= 0.02 / nv
                    pp = ob.centroid(ob.R[prev], ob.t[prev]) + v
                else:
                    Rp = ob.R[prev].copy(); pp = ob.centroid(ob.R[prev], ob.t[prev])
                R, t = Rp, pp - ob.s * Rp @ ob.c
                vis = np.isfinite(ob.T[ik, g, 0]) & (ob.Cf[ik, g] > conf_min)
                prior = (ob.R[prev], ob.centroid(ob.R[prev], ob.t[prev]),
                         1.0 / self.seq_sig_rot ** 2, 1.0 / self.seq_sig_pos ** 2)
                pts = None
                if vis.sum() >= 12:
                    li, lw = ob.lw(Xk[vis])
                    pts = (Xk[vis], li, lw, ob.T[ik[vis], g], ob.Cf[ik[vis], g])
                R, t = self.multistart_fit(ob, g, pts, R, t, prior, gnc)
                ob.R[g], ob.t[g] = R, t
                if log_every and g % log_every == 0:
                    self.log(f'      seq {ob.name} f{g}: {int(vis.sum())} key pts (key f{key})')
                fresh = ob.q == g        # tracks seeded at this frame: lift now, they have no drift here
                if vis.sum() < max(200, rekey_frac * len(ik)):
                    key = g
                    Xk, ik = self.lift_at(ob, key, conf_min, max_pts)
                elif fresh.any() and self.seq_fresh:
                    Xn, inn = self.lift_at(ob, g, conf_min, max_pts, only=np.where(fresh)[0])
                    keep = ~np.isin(ik, inn)
                    Xk, ik = np.r_[Xk[keep], Xn], np.r_[ik[keep], inn]
                pprev, prev = prev, g
                g += direction

    def spline_refine(self, ob, step, rounds=3, edges=True, inner=4, w_floor=0.03, region=False):
        """Continuous-time finish (Tirado & Civera 2022 style): the trajectory becomes a cubic B-spline whose knots are
        dense in fast motion and `step` frames apart in slow drift; frames whose own fit is bad (dust, occlusion) start
        with ~no say. Then tracks + outlines + creases refine the spline's control points, so every frame is fitted
        while the motion stays C2-smooth (no stutter, no shake)."""
        from scipy.interpolate import BSpline
        from .smooth import smooth_poses, quality_weights, adaptive_knots, outline_trust
        F = ob.F
        self.update_sil(ob)
        q = np.maximum(np.minimum(quality_weights(self.stats(ob)), outline_trust(ob.rag)), w_floor)
        rv = np.array([rvec_of(R) for R in ob.R])
        m = F // 2
        lr = np.array([rvec_of(R @ ob.R[m].T) for R in ob.R])
        kn = adaptive_knots(lr, ob.t, q, slow_step=step)
        # no knots inside untrusted stretches (dust, occlusion): the curve crosses them as ONE smooth piece pinned by
        # the clean frames on both sides, so biased evidence there can't bend it (it can only nudge it)
        low = q < 0.2
        kn = np.array([k for k in kn if not low[max(int(np.floor(k)) - 1, 0):int(np.ceil(k)) + 2].any()])
        rv_s, t_s = smooth_poses(rv, ob.t, step, q, adaptive=True, inner=kn)
        ob.R = np.array([orthonormal(rodrigues(v)) for v in rv_s]); ob.t = t_s.copy()
        T = np.r_[[0.0] * 4, kn, [F - 1.0] * 4]
        Bm = BSpline.design_matrix(np.arange(F, dtype=float), T, 3).toarray()
        if not hasattr(self, '_B'):
            self._B = {}
        self._B[ob.name] = np.kron(Bm, np.eye(6))
        if not hasattr(self, '_W'):
            self._W = {}
        self._W[ob.name] = np.maximum(q, w_floor)
        self.log(f'      spline {ob.name}: {len(kn)} knots at {[int(round(x)) for x in kn]}; '
                 f'{int((q < 0.2).sum())} low-trust frames')
        was = getattr(self, 'region', False)
        self.region = region and getattr(self, 'rgb', None) is not None
        try:
            for _ in range(rounds):
                self.update_sil(ob)
                if edges:
                    self.update_edges(ob)
                self.intersect(ob)
                self.pose_lm(ob, inner)
        finally:
            self._B.pop(ob.name, None); self._W.pop(ob.name, None); self.region = was

    def reseq_from_best(self, ob):
        """Real-footage repair: once the joint has converged in the well-observed middle, re-run the
        keyframe sequential sweep from the best-fitting middle frame (its pose is now trustworthy, so
        the lifted points are right) and keep, frame by frame, whichever pose explains tracks + outline
        better. Fixes ends that started on the wrong (mirror) branch. Then re-lift all tracks."""
        score = lambda st: [(x.get('trk_med') if x.get('trk_med') is not None else 99.0) +
                            (x.get('sil_med') if x.get('sil_med') is not None else 99.0) for x in st]
        self.update_sil(ob)
        s0 = score(self.stats(ob)); R0, t0 = ob.R.copy(), ob.t.copy()
        F = ob.F
        a = min(range(F // 4, 3 * F // 4), key=lambda i: s0[i])
        self.sequential(ob, a)
        self.update_sil(ob)
        s1 = score(self.stats(ob))
        take = [i for i in range(F) if s1[i] < s0[i]]
        for i in range(F):
            if i not in take:
                ob.R[i], ob.t[i] = R0[i], t0[i]
        self.update_sil(ob)
        self.lift(ob)
        self.log(f'      reseq {ob.name} from f{a}: took {len(take)}/{F} frames '
                 f'(score median {np.median(s0):.2f} -> {np.median([min(x, y) for x, y in zip(s0, s1)]):.2f})')

    # ------------------------------------------------------------------ registration offset
    def _offset_pose(self, ob, R, t, w, d):
        """Model placed inside the track structure by an object-frame offset (rotation w about the
        centroid, translation d): R' = R dR, t' = t + s R (c - dR c + d)."""
        dR = rodrigues(w)
        Rn = R @ dR
        tn = t + ob.s * np.einsum('fij,j->fi', R, ob.c - dR @ ob.c + d)
        return Rn, tn

    def register_offset(self, ob, frames=None, step=4, slide_mm=40.0, spin_deg=10.0, trunc=12.0,
                        w_edge=0.5, rounds=2):
        """GeoTracker-style registration of the model to the tracked motion.
        Point tracks fix the RELATIVE motion between frames but not where the model sits under the
        texture: a common slide along the part or spin about it changes nothing for the tracks. That
        common offset is found here from geometry seen across many frames at once: the outline
        (both directions, image border excluded) and the model's inner feature lines against image
        edges (shoulders, ends, creases), as a truncated chamfer distance. Coarse grid over slide x spin,
        then a local 6-DOF refinement. The anchors are moved with the model so the tracks are unchanged."""
        from scipy.optimize import minimize
        W, H = ob.W_img, ob.H_img
        F = ob.F
        fr = list(range(0, F, step)) if frames is None else list(frames)
        Vc = ob.mesh.V
        ev, E = np.linalg.eigh(np.cov((ob.V0 - ob.c).T))
        long_ax = E[:, -1]
        for rnd in range(rounds):
            data = []
            for f in fr:
                vi, uv = ob.mesh.rim(self.Km(f), rvec_of(ob.R[f]), ob.t[f], W, H)
                if len(vi) > 1500:
                    vi = vi[self.rng.choice(len(vi), 1500, replace=False)]
                Xs = [Vc[vi]]; ws = [np.ones(len(vi))]
                if w_edge > 0 and self.gray is not None:
                    Xr, _ = crease_samples(ob.mesh, self.Km(f), rvec_of(ob.R[f]), ob.t[f], W, H)
                    if len(Xr) > 1500:
                        Xr = Xr[self.rng.choice(len(Xr), 1500, replace=False)]
                    if len(Xr):
                        Xs.append(ob.deform(Xr, *ob.lw(Xr))); ws.append(np.full(len(Xr), w_edge))
                    g = cv2.GaussianBlur(self.gray[f], (0, 0), 1.0)
                    ed = cv2.Canny(g, 20, 60)
                else:
                    ed = np.zeros((H, W), np.uint8)
                P, _ = ob.img_ct[f]
                bd = (P[:, 0] > 3) & (P[:, 0] < W - 4) & (P[:, 1] > 3) & (P[:, 1] < H - 4)
                P = P[bd]
                cont = np.zeros((H, W), np.uint8)
                if len(P):
                    cont[np.clip(P[:, 1].round().astype(int), 0, H - 1), np.clip(P[:, 0].round().astype(int), 0, W - 1)] = 255
                dt_c = cv2.distanceTransform(255 - cont, cv2.DIST_L2, 3)
                dt_e = cv2.distanceTransform(255 - np.maximum(ed, cont), cv2.DIST_L2, 3)
                if len(P) > 800:
                    P = P[self.rng.choice(len(P), 800, replace=False)]
                data.append((f, Xs, ws, dt_c, dt_e, P, len(vi)))
            Rall, tall = ob.R.copy(), ob.t.copy()

            def frame_terms(item, Rn, tn):
                # the cost terms of one frame, in a fixed order (summed by the caller in that order)
                f, Xs, ws, dt_c, dt_e, P, nrim = item
                K = self.Km(f); out = []
                for k, (X, w) in enumerate(zip(Xs, ws)):
                    Xc = ob.s * X @ Rn[f].T + tn[f]
                    z = np.maximum(Xc[:, 2], 1e-6)
                    u = K[0, 0] * Xc[:, 0] / z + K[0, 2]; v = K[1, 1] * Xc[:, 1] / z + K[1, 2]
                    ins = (u > 3) & (u < W - 4) & (v > 3) & (v < H - 4) & (Xc[:, 2] > 1e-6)
                    dt = dt_c if k == 0 else dt_e
                    dd = np.full(len(X), trunc)          # a sample pushed off screen costs the maximum
                    dd[ins] = np.minimum(dt[v[ins].astype(int), u[ins].astype(int)], trunc)
                    out.append(float((w * dd ** 2).sum()) / max(1, len(X)))
                    if k == 0 and len(P):
                        q = np.c_[u[ins], v[ins]]
                        if len(q) > 5:
                            d2, _ = cKDTree(q).query(P)
                            out.append(float((np.minimum(d2, trunc) ** 2).sum()) / len(P))
                        else:
                            out.append(trunc ** 2)
                return out

            pool = _frame_pool()

            def cost(x):
                Rn, tn = self._offset_pose(ob, Rall, tall, x[:3], x[3:])
                tot = 0.0
                # frames run in parallel threads (NumPy and the KD-tree release the GIL); the terms are added in the
                # original sequential order, so the result is bit-identical to the single-thread loop
                for vals in (pool.map(lambda it: frame_terms(it, Rn, tn), data) if pool else
                             (frame_terms(it, Rn, tn) for it in data)):
                    for v_ in vals:
                        tot += v_
                # bounded search: slide/spin within the asked range, everything else small
                sl_ = x[3:] @ long_ax; sp_ = x[:3] @ long_ax
                orot = np.linalg.norm(x[:3] - sp_ * long_ax); osh = np.linalg.norm(x[3:] - sl_ * long_ax) * ob.s
                over = max(0.0, abs(sl_) * ob.s - 1.25 * slide_mm / 1000) / 0.002 + \
                    max(0.0, abs(sp_) - np.radians(1.25 * spin_deg)) / np.radians(0.5) + \
                    max(0.0, orot - np.radians(3.0)) / np.radians(0.5) + max(0.0, osh - 0.010) / 0.002
                return tot + len(data) * trunc ** 2 * over ** 2

            base = cost(np.zeros(6))
            sl = np.linspace(-slide_mm, slide_mm, int(2 * slide_mm / 4) + 1) / 1000 / ob.s
            sp = np.radians(np.linspace(-spin_deg, spin_deg, int(2 * spin_deg / 2.5) + 1))
            grid = []
            for a in sp:
                for b in sl:
                    x = np.r_[a * long_ax, b * long_ax]
                    grid.append((cost(x), x))
            grid.sort(key=lambda z: z[0])
            best = (base, np.zeros(6))
            for c0, x0 in grid[:2] + [(base, np.zeros(6))]:
                r = minimize(cost, x0, method='Powell', options=dict(xtol=1e-4, ftol=1e-4, maxfev=350))
                if r.fun < best[0]:
                    best = (r.fun, r.x)
            x = best[1]
            self.log(f'      register {ob.name} round {rnd}: chamfer {base:.1f} -> {best[0]:.1f}; '
                     f'slide {1000 * ob.s * x[3:] @ long_ax:+.1f} mm, spin {np.degrees(x[:3] @ long_ax):+.2f} deg, '
                     f'other rot {np.degrees(np.linalg.norm(x[:3] - (x[:3] @ long_ax) * long_ax)):.2f} deg, '
                     f'other shift {1000 * ob.s * np.linalg.norm(x[3:] - (x[3:] @ long_ax) * long_ax):.1f} mm')
            if best[0] >= base - 1e-6:
                break
            ob.R, ob.t = self._offset_pose(ob, ob.R, ob.t, x[:3], x[3:])
            ob.R = np.array([orthonormal(R) for R in ob.R])
            if ob.X is not None:
                dR = rodrigues(x[:3])
                ob.X = (ob.X - ob.c - x[3:]) @ dR + ob.c
                ob.X0 = (ob.X0 - ob.c - x[3:]) @ dR + ob.c
                ob.Xn = ob.Xn @ dR
            if np.abs(x).max() < 1e-6:
                break

    def offset_lm(self, ob, iters=4, lam=1e-3):
        """Sub-pixel version of register_offset inside the joint solve: one 6-DOF object-frame offset
        shared by all frames (anchors move with it, so the tracks are unchanged), fitted to the outline
        and crease terms of every frame at once. A pose change (w, d) in camera space per frame equals
        the object-frame offset (om, de) through w = R om, d = s R de."""
        F = ob.F
        TB = [[T for T in (ob.sil[f], ob.edge[f]) if T is not None] for f in range(F)]

        def total(R, t):
            return sum(self.eval_term(ob, f, T, R[f], t[f])['cost'] for f in range(F) for T in TB[f])
        cur = total(ob.R, ob.t)
        x_all = np.zeros(6)
        for it in range(iters):
            H = np.zeros((6, 6)); g = np.zeros(6)
            for f in range(F):
                if not TB[f]:
                    continue
                A = np.zeros((6, 6)); A[:3, :3] = ob.R[f]; A[3:, 3:] = ob.s * ob.R[f]
                for T in TB[f]:
                    o = self.eval_term(ob, f, T, ob.R[f], ob.t[f], need=('pose',))
                    H += A.T @ o['H'] @ A; g += A.T @ o['g']
            # step prior: the shared offset moves only where outline + creases clearly ask for it
            wp = np.r_[np.full(3, 1.0 / np.radians(0.1) ** 2), np.full(3, (ob.s / 0.0003) ** 2)]
            H += np.diag(wp); g += wp * x_all
            D = np.diag(H).copy() + 1e-12
            ok = False
            for _ in range(8):
                x = -np.linalg.solve(H + lam * np.diag(D), g)
                Rn, tn = self._offset_pose(ob, ob.R, ob.t, x[:3], x[3:])
                c = total(Rn, tn) + float((wp * (x_all + x) ** 2).sum())
                if c < cur:
                    ok = True; lam = max(lam / 3, 1e-8)
                    break
                lam *= 5
            if not ok:
                break
            cur = c
            ob.R = np.array([orthonormal(R) for R in Rn]); ob.t = tn
            if ob.X is not None:
                dR = rodrigues(x[:3])
                ob.X = (ob.X - ob.c - x[3:]) @ dR + ob.c
                ob.X0 = (ob.X0 - ob.c - x[3:]) @ dR + ob.c
                ob.Xn = ob.Xn @ dR
            x_all += x
            if np.abs(x).max() < 1e-7:
                break
        return x_all

    # ------------------------------------------------------------------ driver
    def stats(self, ob):
        out = []
        for f in range(ob.F):
            st = {}
            tt = self.track_term(ob, f)
            if tt is not None:
                e = self.eval_term(ob, f, tt, ob.R[f], ob.t[f])['e']
                st['trk_n'] = int(len(e)); st['trk_med'] = float(np.median(e))
                st['trk_p90'] = float(np.percentile(e, 90))
            for key, T in (('sil', ob.sil[f]), ('edge', ob.edge[f])):
                if T is not None:
                    e = self.eval_term(ob, f, T, ob.R[f], ob.t[f])['e']
                    st[f'{key}_n'] = int(len(e)); st[f'{key}_med'] = float(np.median(e))
            out.append(st)
        return out

    def _log_state(self, label):
        parts = []
        for ob in self.objs:
            st = self.stats(ob)
            tm = [s['trk_med'] for s in st if 'trk_med' in s]
            sm = [s['sil_med'] for s in st if 'sil_med' in s]
            em = [s['edge_med'] for s in st if 'edge_med' in s]
            f = lambda v: f'{np.median(v):.2f}' if v else '-'
            parts.append(f'{ob.name}: trk {f(tm)} ({ob.alive.sum()}) sil {f(sm)} edge {f(em)}')
        msg = f'    {label}: ' + ' | '.join(parts) + (f' | focal x{self.m:.3f}' if self.focal else '')
        if getattr(self, 'on_state', None) is not None:
            msg += self.on_state(label)
        self.log(msg)
        self.history.append(msg)

    def solve(self, anchors, pre=3, joint=7, inner=4, use_tracks=True, edges=True, shape=True,
              sig_track=(8, 4, 2.5, 1.5), sig_sil=(4, 2.5, 1.5), gates=(60, 40, 25, 15, 10),
              edge_from=2, edge_search=(10, 6, 4), shape_from=2, prune_from=2, prune_abs=(10, 6, 4),
              register=True, register_again=2, sequential=True, reseq_at=None,
              spline_step=None, spline_rounds=3, spline_region=False):
        # 1. outline-only
        for ob in self.objs:
            X, ob.X = ob.X, None
            for o in range(pre):
                self.gate = gates[min(o, len(gates) - 1)]
                self.sig_sil = 4.0 if o == 0 else 2.0
                self.update_sil(ob)
                self.pose_lm(ob, inner)
        self._log_state('outline fit')
        if not use_tracks:
            return
        # 2. sequential frame-to-frame from each object's anchor frame
        self.gate, self.sig_sil = 25, 2.0
        if sequential:
            for ob, a in zip(self.objs, anchors):
                self.sequential(ob, a)
            self._log_state('sequential')
        if register:
            for ob in self.objs:
                self.register_offset(ob)
            self._log_state('registered')
        # 3. joint
        for ob in self.objs:
            self.lift(ob)
        for k in range(joint):
            self.sig_track = sig_track[min(k, len(sig_track) - 1)]
            self.sig_sil = sig_sil[min(k, len(sig_sil) - 1)]
            self.gate = gates[min(k + 2, len(gates) - 1)]
            self.edge_search = edge_search[min(max(k - edge_from, 0), len(edge_search) - 1)]
            for ob in self.objs:
                self.update_sil(ob)
                if edges and k >= edge_from:
                    self.update_edges(ob)
                self.intersect(ob)
                self.pose_lm(ob, inner)
                if edges and k >= edge_from:
                    self.offset_lm(ob)
            if (shape and k >= shape_from) or (self.focal and k >= shape_from):
                self.global_lm(shape=shape and k >= shape_from, focal=self.focal and k >= shape_from)
            if k >= prune_from:
                for ob in self.objs:
                    self.prune(ob, prune_abs[min(k - prune_from, len(prune_abs) - 1)])
            if reseq_at is not None and k == reseq_at:
                for ob in self.objs:
                    self.reseq_from_best(ob)
            if register and k == register_again:
                for ob in self.objs:
                    self.register_offset(ob, rounds=1, slide_mm=12.0, spin_deg=5.0)
            self._log_state(f'joint {k}')
        if spline_step:
            for ob in self.objs:
                try:
                    self.spline_refine(ob, spline_step, spline_rounds, edges, inner, region=spline_region)
                except Exception as e:  # never lose the solve to this stage; the exporter still smooths
                    self.log(f'      spline refine {ob.name} FAILED: {e!r}')
            self._log_state('spline')
