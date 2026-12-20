"""Mesh objects: fast OBJ load, per-object sub-meshes, embree ray casting, silhouette helpers."""
import os
import numpy as np
import cv2
import trimesh

from .camera import rodrigues, project


def load_obj(path, cache=True):
    """Minimal OBJ reader (v + f, any polygon size, fan triangulation). Keeps point order."""
    npz = os.path.splitext(path)[0] + '.mt_cache.npz'
    if cache and os.path.exists(npz) and os.path.getmtime(npz) > os.path.getmtime(path):
        d = np.load(npz)
        return d['V'], d['F']
    V, tris = [], []
    with open(path, 'r') as fh:
        for line in fh:
            if line.startswith('v '):
                V.append(line.split()[1:4])
            elif line.startswith('f '):
                idx = [int(t.split('/')[0]) for t in line.split()[1:]]
                idx = [i - 1 if i > 0 else len(V) + i for i in idx]
                for k in range(1, len(idx) - 1):
                    tris.append((idx[0], idx[k], idx[k + 1]))
    V = np.asarray(V, np.float64)
    F = np.asarray(tris, np.int64)
    if cache:
        np.savez(npz, V=V, F=F)
    return V, F


class MeshObject:
    """One rigid object. Vertices in object (rest) space; pose = (rvec, tvec) on scale*X."""

    def __init__(self, name, V, F, scale=1.0):
        used = np.unique(F)
        remap = -np.ones(len(V), np.int64)
        remap[used] = np.arange(len(used))
        self.name = name
        self.src_index = used                  # index into the full point list
        self.V = V[used]
        self.F = remap[F]
        self.scale = float(scale)
        self.V_rest = self.V.copy()
        self._build()

    def _build(self):
        self.tm = trimesh.Trimesh(self.V, self.F, process=False)
        self.N = np.asarray(self.tm.vertex_normals, np.float64)
        if not hasattr(self, '_E'):
            self._edges()

    def _edges(self):
        """Edge -> (face a, face b) adjacency; b = -1 on open boundaries. Topology only (survives deformation)."""
        F = self.F
        nV = len(self.V) + 1
        he = np.r_[F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]
        fid = np.r_[np.arange(len(F)), np.arange(len(F)), np.arange(len(F))]
        a, b = he.min(1), he.max(1)
        key = a * nV + b
        order = np.argsort(key, kind='stable')
        ks, fs = key[order], fid[order]
        first = np.r_[True, ks[1:] != ks[:-1]]
        starts = np.nonzero(first)[0]
        cnt = np.diff(np.r_[starts, len(ks)])
        E = np.c_[ks[starts] // nV, ks[starts] % nV]
        fa = fs[starts]
        fb = np.where(cnt >= 2, fs[np.minimum(starts + 1, len(fs) - 1)], -1)
        self._E, self._EF = E, np.c_[fa, fb]

    def set_deformed(self, Vd):
        """Replace the current (deformed) vertex positions; rest positions stay in V_rest."""
        self.V = np.asarray(Vd, np.float64)
        self._build()

    def rest_of(self, loc, tri):
        """Map points on the current mesh (object space) to rest space via barycentric coords."""
        A, B, Cc = (self.V[self.F[tri, k]] for k in range(3))
        v0, v1, v2 = B - A, Cc - A, loc - A
        d00 = (v0 * v0).sum(1); d01 = (v0 * v1).sum(1); d11 = (v1 * v1).sum(1)
        d20 = (v2 * v0).sum(1); d21 = (v2 * v1).sum(1)
        den = d00 * d11 - d01 * d01
        den = np.where(np.abs(den) < 1e-30, 1e-30, den)
        b1 = (d11 * d20 - d01 * d21) / den
        b2 = (d00 * d21 - d01 * d20) / den
        b0 = 1 - b1 - b2
        R = self.V_rest
        return b0[:, None] * R[self.F[tri, 0]] + b1[:, None] * R[self.F[tri, 1]] + b2[:, None] * R[self.F[tri, 2]]

    def rest_normals(self, tri):
        A, B, Cc = (self.V_rest[self.F[tri, k]] for k in range(3))
        n = np.cross(B - A, Cc - A)
        return n / (np.linalg.norm(n, axis=1, keepdims=True) + 1e-30)

    # ------------------------------------------------------------------ projection
    def project(self, K, rvec, t, X=None):
        X = self.V if X is None else X
        return project(K, rodrigues(rvec), np.asarray(t, float), self.scale * X)

    def raycast(self, K, rvec, t, uv, rest=False):
        """Cast rays through pixels uv (n,2). Returns object-space hits (n,3) (nan = miss) and normals."""
        Rc = rodrigues(rvec)
        t = np.asarray(t, float)
        Kinv = np.linalg.inv(K)
        d_cam = np.c_[uv, np.ones(len(uv))] @ Kinv.T
        d_obj = d_cam @ Rc  # Rc^T d
        d_obj /= np.linalg.norm(d_obj, axis=1, keepdims=True)
        o_obj = (-(Rc.T @ t)) / self.scale
        O = np.repeat(o_obj[None], len(uv), 0)
        loc, ray_i, tri_i = self.tm.ray.intersects_location(O, d_obj, multiple_hits=False)
        X = np.full((len(uv), 3), np.nan)
        Nn = np.full((len(uv), 3), np.nan)
        if len(ray_i):
            X[ray_i] = loc
            Nn[ray_i] = self.tm.face_normals[tri_i]
        if rest:
            Xr = np.full((len(uv), 3), np.nan); Nr = np.full((len(uv), 3), np.nan)
            if len(ray_i):
                Xr[ray_i] = self.rest_of(loc, tri_i)
                Nr[ray_i] = self.rest_normals(tri_i)
            return X, Nn, Xr, Nr
        return X, Nn

    # ------------------------------------------------------------------ silhouettes
    def mask(self, K, rvec, t, W, H, fill=True):
        """Render a filled silhouette mask (uint8) by rasterising all triangles."""
        uv, z = self.project(K, rvec, t)
        m = np.zeros((H, W), np.uint8)
        if (z <= 0).any():
            keep = (z[self.F] > 0).all(1)
            Fv = self.F[keep]
        else:
            Fv = self.F
        pts = np.round(uv[Fv] * 4).astype(np.int32)  # 2 bits of subpixel precision
        cv2.fillPoly(m, pts, 255, lineType=cv2.LINE_8, shift=2)
        if fill:
            # one fillPoly call over many triangles fills even-odd: overlaps cancel into holes.
            # The outer contour is right, so refill everything inside it (the parts have no holes).
            cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
            m = np.zeros_like(m)
            cv2.drawContours(m, cs, -1, 255, -1)
        return m

    def rim(self, K, rvec, t, W, H, **kw):
        """Vertices on the OUTER occluding contour (exact): endpoints of mesh edges whose two faces
        face opposite ways relative to the camera, kept only where a ray 1 px outside misses the object."""
        return self.silhouette(K, rvec, t, W, H, **kw)

    def silhouette(self, K, rvec, t, W, H, probe_px=1.0, max_pts=6000):
        Rc = rodrigues(rvec)
        t = np.asarray(t, float)
        Xc = self.scale * self.V @ Rc.T + t
        A, B, C = Xc[self.F[:, 0]], Xc[self.F[:, 1]], Xc[self.F[:, 2]]
        n = np.cross(B - A, C - A)
        front = (n * A).sum(1) < 0
        fa, fb = self._EF[:, 0], self._EF[:, 1]
        sil = np.where(fb >= 0, front[fa] != front[np.maximum(fb, 0)], front[fa])
        E = self._E[sil]
        ff = np.where(front[fa[sil]], fa[sil], np.maximum(fb[sil], 0))   # the front-facing face of each edge
        if not len(E):
            return np.zeros(0, np.int64), np.zeros((0, 2))
        z = Xc[:, 2]
        okz = (z[E[:, 0]] > 0) & (z[E[:, 1]] > 0)
        E, ff = E[okz], ff[okz]
        uv0 = Xc[E[:, 0], :2] / z[E[:, 0], None] * [K[0, 0], K[1, 1]] + K[:2, 2]
        uv1 = Xc[E[:, 1], :2] / z[E[:, 1], None] * [K[0, 0], K[1, 1]] + K[:2, 2]
        Fc = Xc[self.F[ff]].mean(1)
        uvf = Fc[:, :2] / Fc[:, 2:3] * [K[0, 0], K[1, 1]] + K[:2, 2]
        e = uv1 - uv0
        out = np.c_[e[:, 1], -e[:, 0]]
        out /= np.linalg.norm(out, axis=1, keepdims=True) + 1e-12
        flip = ((uvf - 0.5 * (uv0 + uv1)) * out).sum(1) > 0
        out[flip] *= -1
        # per-vertex outward direction (sum over its silhouette edges)
        vi = E.ravel()
        od = np.repeat(out, 2, 0)
        uniq, inv = np.unique(vi, return_inverse=True)
        acc = np.zeros((len(uniq), 2))
        np.add.at(acc, inv, od)
        acc /= np.linalg.norm(acc, axis=1, keepdims=True) + 1e-12
        uv = Xc[uniq, :2] / z[uniq, None] * [K[0, 0], K[1, 1]] + K[:2, 2]
        inb = (uv[:, 0] > -2) & (uv[:, 0] < W + 1) & (uv[:, 1] > -2) & (uv[:, 1] < H + 1)
        uniq, uv, acc = uniq[inb], uv[inb], acc[inb]
        if len(uniq) > max_pts:
            k = np.random.default_rng(0).choice(len(uniq), max_pts, replace=False)
            uniq, uv, acc = uniq[k], uv[k], acc[k]
        if not len(uniq):
            return uniq, uv
        hit, _ = self.raycast(K, rvec, t, uv + probe_px * acc)
        outer = np.isnan(hit[:, 0])
        return uniq[outer], uv[outer]

    def rim_band(self, K, rvec, t, W, H, scale_down=2, ndotv=0.45, band=1.6):
        """Vertices on the outer silhouette: projected within `band` px (at reduced res) of the
        boundary of a splatted mask and roughly perpendicular to the view ray."""
        uv, z = self.project(K, rvec, t)
        w, h = W // scale_down, H // scale_down
        p = (uv + 0.5) / scale_down - 0.5
        ok = (z > 0) & (p[:, 0] > -50) & (p[:, 0] < w + 50) & (p[:, 1] > -50) & (p[:, 1] < h + 50)
        pi = np.round(p).astype(int)
        inb = ok & (pi[:, 0] >= 0) & (pi[:, 0] < w) & (pi[:, 1] >= 0) & (pi[:, 1] < h)
        m = np.zeros((h, w), np.uint8)
        m[pi[inb, 1], pi[inb, 0]] = 255
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        edge = m - cv2.erode(m, np.ones((3, 3), np.uint8))
        dt = cv2.distanceTransform(255 - edge, cv2.DIST_L2, 3)
        d = np.full(len(uv), 1e9)
        d[inb] = dt[pi[inb, 1], pi[inb, 0]]
        # view-ray test
        Rc = rodrigues(rvec)
        Xc = self.scale * self.V @ Rc.T + t
        Nc = self.N @ Rc.T
        v = Xc / np.linalg.norm(Xc, axis=1, keepdims=True)
        nd = np.abs((Nc * v).sum(1))
        sel = np.where((d <= band) & (nd < ndotv))[0]
        return sel, uv[sel]


def raymap(obj, K, rvec, t, W, H, pad=4, crop=False):
    """Ray-cast every pixel of the object's projected box. Returns dict of (H,W) maps:
    hit (bool), depth (camera z), n (camera-space face normal, facing the camera), X (object space).
    crop=True: the maps cover only the box (plus `pad`), and out['box'] = (x0, y0) is its corner in the image."""
    uv, z = obj.project(K, rvec, t)
    ok = z > 0

    def empty(h, w, box=(0, 0)):
        return dict(hit=np.zeros((h, w), bool), depth=np.full((h, w), np.inf), n=np.zeros((h, w, 3)),
                    X=np.full((h, w, 3), np.nan), tri=np.full((h, w), -1, np.int64), box=box)
    if not ok.any():
        return empty(1, 1) if crop else empty(H, W)
    x0, y0 = np.floor(np.clip(uv[ok].min(0) - pad, 0, [W - 1, H - 1])).astype(int)
    x1, y1 = np.ceil(np.clip(uv[ok].max(0) + pad, 0, [W - 1, H - 1])).astype(int)
    if x1 <= x0 or y1 <= y0:
        return empty(1, 1) if crop else empty(H, W)
    out = empty(y1 - y0 + 1, x1 - x0 + 1, (x0, y0)) if crop else empty(H, W)
    ox, oy = (x0, y0) if crop else (0, 0)
    gy, gx = np.mgrid[y0:y1 + 1, x0:x1 + 1]
    pix = np.c_[gx.ravel(), gy.ravel()].astype(float)
    Rc = rodrigues(rvec)
    t = np.asarray(t, float)
    d_cam = np.c_[(pix[:, 0] - K[0, 2]) / K[0, 0], (pix[:, 1] - K[1, 2]) / K[1, 1], np.ones(len(pix))]
    d_obj = d_cam @ Rc
    d_obj /= np.linalg.norm(d_obj, axis=1, keepdims=True)
    o_obj = (-(Rc.T @ t)) / obj.scale
    loc, ri, ti = obj.tm.ray.intersects_location(np.repeat(o_obj[None], len(pix), 0), d_obj, multiple_hits=False)
    if not len(ri):
        return out
    px = pix[ri].astype(int) - [ox, oy]
    Xc = obj.scale * loc @ Rc.T + t
    nc = obj.tm.face_normals[ti] @ Rc.T
    flip = (nc * Xc).sum(1) > 0
    nc[flip] *= -1
    out['hit'][px[:, 1], px[:, 0]] = True
    out['depth'][px[:, 1], px[:, 0]] = Xc[:, 2]
    out['n'][px[:, 1], px[:, 0]] = nc
    out['X'][px[:, 1], px[:, 0]] = loc
    out['tri'][px[:, 1], px[:, 0]] = ti
    return out


def feature_lines(rm, angle_deg=25.0, depth_jump=0.01):
    """Lines where the surface normal turns sharply or depth jumps (creases, face boundaries,
    silhouette). rm: output of raymap. Returns uint8 mask."""
    n, hit, dep = rm['n'], rm['hit'], rm['depth']
    c = np.cos(np.radians(angle_deg))
    m = np.zeros(hit.shape, bool)
    for dy, dx in ((0, 1), (1, 0)):
        a_n = n[:n.shape[0] - dy, :n.shape[1] - dx]; b_n = n[dy:, dx:]
        a_h = hit[:hit.shape[0] - dy, :hit.shape[1] - dx]; b_h = hit[dy:, dx:]
        a_d = dep[:dep.shape[0] - dy, :dep.shape[1] - dx]; b_d = dep[dy:, dx:]
        both = a_h & b_h
        e = (both & (((a_n * b_n).sum(-1) < c) | (np.abs(a_d - b_d) > depth_jump))) | (a_h ^ b_h)
        m[:m.shape[0] - dy, :m.shape[1] - dx] |= e
    return (m * 255).astype(np.uint8)
