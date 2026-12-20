"""Low-dimensional shape correction: a trilinear free-form deformation lattice over an object's
rest bounding box. One lattice per object, shared by every frame.

  X' = X + sum_k w_k(X) D_k        (8 corner weights per point)

Priors keep it honest:
  smoothness  : each control displacement close to the mean of its grid neighbours
  magnitude   : small displacements
  gauge       : no net translation / rotation / scale (the pose owns those)
"""
import numpy as np


class Lattice:
    def __init__(self, V, dims=(3, 12, 2), pad=0.02):
        V = np.asarray(V, float)
        lo, hi = V.min(0), V.max(0)
        ext = np.maximum(hi - lo, 1e-6)
        self.lo = lo - pad * ext
        self.hi = hi + pad * ext
        self.dims = np.array(dims, int)
        nx, ny, nz = self.dims
        g = np.stack(np.meshgrid(np.linspace(0, 1, nx), np.linspace(0, 1, ny), np.linspace(0, 1, nz),
                                 indexing='ij'), -1).reshape(-1, 3)
        self.ctrl = self.lo + g * (self.hi - self.lo)
        self.n = len(self.ctrl)
        self.D = np.zeros((self.n, 3))
        self._nbrs = self._neighbours()

    def _index(self, i, j, k):
        nx, ny, nz = self.dims
        return (i * ny + j) * nz + k

    def _neighbours(self):
        nx, ny, nz = self.dims
        out = []
        for i in range(nx):
            for j in range(ny):
                for k in range(nz):
                    nb = []
                    for di, dj, dk in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
                        a, b, c = i + di, j + dj, k + dk
                        if 0 <= a < nx and 0 <= b < ny and 0 <= c < nz:
                            nb.append(self._index(a, b, c))
                    out.append(nb)
        return out

    def weights(self, X):
        """X (n,3) rest coords -> idx (n,8), w (n,8). Points outside the box clamp to its faces."""
        X = np.asarray(X, float)
        u = (X - self.lo) / (self.hi - self.lo) * (self.dims - 1)
        u = np.clip(u, 0, self.dims - 1 - 1e-9)
        i0 = np.minimum(np.floor(u).astype(int), self.dims - 2)
        fr = u - i0
        idx = np.zeros((len(X), 8), int); w = np.zeros((len(X), 8))
        c = 0
        for dx in (0, 1):
            for dy in (0, 1):
                for dz in (0, 1):
                    idx[:, c] = self._index(i0[:, 0] + dx, i0[:, 1] + dy, i0[:, 2] + dz)
                    w[:, c] = (fr[:, 0] if dx else 1 - fr[:, 0]) * (fr[:, 1] if dy else 1 - fr[:, 1]) * \
                              (fr[:, 2] if dz else 1 - fr[:, 2])
                    c += 1
        return idx, w

    def displace(self, idx, w, D=None):
        D = self.D if D is None else D
        return (w[..., None] * D[idx]).sum(-2)

    def apply(self, X, idx=None, w=None):
        if idx is None:
            idx, w = self.weights(X)
        return X + self.displace(idx, w)

    # ------------------------------------------------------------------ priors (linear in D)
    def prior_system(self, sig_smooth, sig_mag, sig_gauge=1e-5):
        """Returns (A, b) with prior cost ||A d + b||^2, d = D.ravel()."""
        n = self.n
        rows = []
        # smoothness: D_i - mean(D_nbrs)
        for i, nb in enumerate(self._nbrs):
            for ax in range(3):
                r = np.zeros(3 * n)
                r[3 * i + ax] = 1.0
                for j in nb:
                    r[3 * j + ax] -= 1.0 / len(nb)
                rows.append(r / sig_smooth)
        # magnitude
        for i in range(n):
            for ax in range(3):
                r = np.zeros(3 * n); r[3 * i + ax] = 1.0 / sig_mag
                rows.append(r)
        # gauge: mean translation, linearised rotation, uniform scale of the control displacements
        c = self.ctrl - self.ctrl.mean(0)
        for ax in range(3):
            r = np.zeros(3 * n); r[ax::3] = 1.0 / n
            rows.append(r / sig_gauge)
        for ax in range(3):   # sum c x d  (rotation)
            r = np.zeros(3 * n)
            a1, a2 = (ax + 1) % 3, (ax + 2) % 3
            r[a2::3] += c[:, a1]
            r[a1::3] -= c[:, a2]
            rows.append(r / (n * np.mean(np.linalg.norm(c, axis=1)) ** 1 * sig_gauge))
        r = np.zeros(3 * n)
        for ax in range(3):
            r[ax::3] = c[:, ax]
        rows.append(r / (n * np.mean(np.linalg.norm(c, axis=1)) * sig_gauge))
        A = np.array(rows)
        b = A @ self.D.ravel()
        return A, b
