"""Model-based edge tracking ("moving edges"): inner model edges (creases, face boundaries) are
projected into the frame and matched to the strongest image edge along their normal.

The bright/dark line where a part's front face meets its side face sits inside the outline;
its position across the part's width measures spin about the long axis, which outlines
alone cannot see.
"""
import numpy as np
import cv2

from ..mesh import raymap, feature_lines


def image_gradients(gray, sigma=1.0):
    g = cv2.GaussianBlur(gray.astype(np.float32), (0, 0), sigma)
    gx = cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3) / 8.0
    gy = cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3) / 8.0
    return gx, gy


def crease_samples(obj, K, rvec, t, W, H, down=2, step=3, angle_deg=25.0, border=6, snap=False):
    """Points on the model's inner feature lines at the current pose.
    Returns rest-space points (n,3) and their 2D across-line directions (n,2) in full-res pixels."""
    w, h = W // down, H // down
    Kd = K.copy()
    Kd[0, 0] /= down; Kd[1, 1] /= down
    Kd[0, 2] = (K[0, 2] + 0.5) / down - 0.5
    Kd[1, 2] = (K[1, 2] + 0.5) / down - 0.5
    # ray-cast and find feature lines on the object's box only (exact: the box has a non-hit margin, so nothing
    # outside it can be a feature line), then work in full-image coordinates
    rm = raymap(obj, Kd, rvec, t, w, h, crop=True)
    if not rm['hit'].any():
        return np.zeros((0, 3)), np.zeros((0, 2))
    bx, by = rm['box']
    fl = feature_lines(rm, angle_deg) > 0
    inner = cv2.erode(rm['hit'].astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    fl &= inner
    cys, cxs = np.nonzero(fl)
    xs, ys = cxs + bx, cys + by
    keep = ((xs + 2 * ys) % step) == 0
    xs, ys = xs[keep], ys[keep]
    ok = (xs > border // down) & (xs < w - border // down) & (ys > border // down) & (ys < h - border // down)
    xs, ys = xs[ok], ys[ok]
    if not len(xs):
        return np.zeros((0, 3)), np.zeros((0, 2))
    # across-line direction from the gradient of a shading proxy (camera-space normal); computed on the full
    # image so blur borders behave exactly as before
    hh, ww = rm['hit'].shape
    nzc = rm['n'][..., 0] * 0.3 + rm['n'][..., 1] * 0.5 - rm['n'][..., 2]
    nz = np.zeros((h, w), np.float32)
    nz[by:by + hh, bx:bx + ww] = np.where(rm['hit'], nzc, 0)
    nz = cv2.GaussianBlur(nz, (0, 0), 1.2)
    gx = cv2.Sobel(nz, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(nz, cv2.CV_32F, 0, 1, ksize=3)
    d = np.c_[gx[ys, xs], gy[ys, xs]]
    nrm = np.linalg.norm(d, axis=1)
    good = nrm > 1e-4
    xs, ys, d = xs[good], ys[good], d[good] / nrm[good, None]
    tri = rm['tri'][ys - by, xs - bx]
    loc = rm['X'][ys - by, xs - bx]
    Xr = obj.rest_of(loc, tri)
    if snap:
        Xr, d = snap_to_creases(obj, Xr, d, K, rvec, t, angle_deg, radius_px=1.5 * down)
    return Xr, d


def sharp_edges(obj, angle_deg=25.0):
    """Rest-space mesh edges whose two faces meet at more than `angle_deg` (the model's true crease lines).
    Cached on the object. Returns (A, B) segment end points, each (k,3)."""
    key = ('_sharp_edges', float(angle_deg))
    if getattr(obj, '_sharp_key', None) == key:
        return obj._sharp
    V, F = obj.V_rest, obj.F
    fn = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    fn /= np.maximum(np.linalg.norm(fn, axis=1, keepdims=True), 1e-30)
    e = np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    fi = np.tile(np.arange(len(F)), 3)
    order = np.lexsort((e[:, 1], e[:, 0])); e, fi = e[order], fi[order]
    same = (e[1:] == e[:-1]).all(1)                      # manifold edge: consecutive pair shares it
    i = np.nonzero(same)[0]
    cosang = (fn[fi[i]] * fn[fi[i + 1]]).sum(1)
    sh = i[cosang < np.cos(np.radians(angle_deg))]
    obj._sharp = (V[e[sh, 0]], V[e[sh, 1]]); obj._sharp_key = key
    return obj._sharp


def snap_to_creases(obj, Xr, d, K, rvec, t, angle_deg, radius_px=3.0):
    """Move each sampled feature point onto the nearest TRUE mesh crease (CAD-model edge tracking): the raster
    sampler lands up to a pixel either side of the crease, which biases the edge cue on narrow bevels.
    Points with no crease within `radius_px` (occluding contours of curved parts) are kept as sampled.
    The across-line direction of a snapped point is the normal of its projected crease segment."""
    from ..camera import rodrigues
    A, B = sharp_edges(obj, angle_deg)
    if not len(A) or not len(Xr):
        return Xr, d
    R = rodrigues(np.asarray(rvec, float)); t = np.asarray(t, float); s = getattr(obj, 'scale', 1.0)
    # pixel footprint in rest units at each point's depth
    zc = (s * Xr @ R.T + t)[:, 2]
    rad = radius_px * np.maximum(zc, 1e-6) / K[0, 0] / s
    # closest point on the nearest crease segments: KD-tree on segment midpoints, then exact projection onto the
    # k nearest segments (dense scanned meshes have >10k short sharp edges, so no all-pairs search)
    from scipy.spatial import cKDTree
    key = id(A)
    if getattr(obj, '_sharp_tree_key', None) != key:
        obj._sharp_tree = cKDTree(0.5 * (A + B)); obj._sharp_tree_key = key
    AB = B - A; L2 = np.maximum((AB * AB).sum(1), 1e-30)
    kq = min(8, len(A))
    _, J = obj._sharp_tree.query(Xr, k=kq)
    J = np.asarray(J).reshape(len(Xr), kq)
    u = np.clip(((Xr[:, None] - A[J]) * AB[J]).sum(-1) / L2[J], 0, 1)
    P = A[J] + u[..., None] * AB[J]
    d2 = ((Xr[:, None] - P) ** 2).sum(-1)
    jj = d2.argmin(1); r = np.arange(len(Xr))
    best_d2, best_P, best_seg = d2[r, jj], P[r, jj], J[r, jj]
    ok = best_d2 <= rad ** 2
    if not ok.any():
        return Xr, d
    Xs = np.where(ok[:, None], best_P, Xr)
    # projected segment direction -> across-line normal
    def proj(X):
        Xc = s * X @ R.T + t
        return Xc[:, :2] / Xc[:, 2:3] * [K[0, 0], K[1, 1]]
    seg = proj(B[best_seg[ok]]) - proj(A[best_seg[ok]])
    nrm = np.c_[-seg[:, 1], seg[:, 0]]
    ln = np.linalg.norm(nrm, axis=1)
    good = ln > 1e-6                                    # a crease seen end-on keeps the sampled direction
    dn = d.copy()
    idx = np.nonzero(ok)[0][good]
    dn[idx] = nrm[good] / ln[good, None]
    return Xs, dn


def _bilinear(img, x, y):
    return cv2.remap(img, x.astype(np.float32), y.astype(np.float32), cv2.INTER_LINEAR,
                     borderMode=cv2.BORDER_CONSTANT, borderValue=0)


def match_edges(uv, n, gx, gy, search=8.0, step=0.5, max_angle_deg=30.0, min_mag=2.0, pick='strongest',
                rel_peak=0.35, tie_px=0.75):
    """For each projected model edge point uv (m,2) with unit normal n (m,2), find an image edge along the
    normal within +-search px whose gradient is aligned with the normal.
    pick='strongest': the strongest edge in the window (old behaviour).
    pick='nearest': the NEAREST local gradient peak that is at least `rel_peak` x the strongest one
      (multiple-hypothesis edge association, Vacchetti et al. 2004 / ViSP moving edges). Narrow bevels put two
      real edges a few px apart; 'strongest' lets both model creases grab the same (stronger) one and biases the
      pose. The solver re-matches every round, so 'nearest' follows the pose as it converges.
      A point is dropped when the two nearest peaks are within `tie_px` of being equally near (ambiguous).
    Returns c (m,2) matched points and valid (m,) bool."""
    if pick == 'nearest':
        return _match_nearest(uv, n, gx, gy, search, step, max_angle_deg, min_mag, rel_peak, tie_px)
    m = len(uv)
    if not m:
        return np.zeros((0, 2)), np.zeros(0, bool)
    ks = np.arange(-search, search + 1e-9, step)
    X = uv[:, None, 0] + ks[None] * n[:, None, 0]
    Y = uv[:, None, 1] + ks[None] * n[:, None, 1]
    Gx = _bilinear(gx, X, Y).reshape(m, -1)
    Gy = _bilinear(gy, X, Y).reshape(m, -1)
    along = np.abs(Gx * n[:, None, 0] + Gy * n[:, None, 1])
    mag = np.sqrt(Gx ** 2 + Gy ** 2) + 1e-9
    aligned = along / mag > np.cos(np.radians(max_angle_deg))
    score = np.where(aligned, along, 0)
    j = np.argmax(score, 1)
    best = score[np.arange(m), j]
    valid = (best > min_mag) & (j > 0) & (j < len(ks) - 1)
    # sub-pixel parabola
    jj = np.clip(j, 1, len(ks) - 2)
    a, b, c = score[np.arange(m), jj - 1], score[np.arange(m), jj], score[np.arange(m), jj + 1]
    den = a - 2 * b + c
    off = np.where(np.abs(den) > 1e-9, 0.5 * (a - c) / den, 0.0)
    off = np.clip(off, -0.5, 0.5)
    k = ks[jj] + off * step
    # ambiguity: reject if a second peak of similar strength exists elsewhere
    sc2 = score.copy()
    for d in range(-3, 4):
        idx = np.clip(j + d, 0, len(ks) - 1)
        sc2[np.arange(m), idx] = 0
    second = sc2.max(1)
    valid &= second < 0.8 * best
    return uv + k[:, None] * n, valid


def _match_nearest(uv, n, gx, gy, search, step, max_angle_deg, min_mag, rel_peak, tie_px):
    m = len(uv)
    if not m:
        return np.zeros((0, 2)), np.zeros(0, bool)
    ks = np.arange(-search, search + 1e-9, step)
    X = uv[:, None, 0] + ks[None] * n[:, None, 0]
    Y = uv[:, None, 1] + ks[None] * n[:, None, 1]
    Gx = _bilinear(gx, X, Y).reshape(m, -1)
    Gy = _bilinear(gy, X, Y).reshape(m, -1)
    along = np.abs(Gx * n[:, None, 0] + Gy * n[:, None, 1])
    mag = np.sqrt(Gx ** 2 + Gy ** 2) + 1e-9
    score = np.where(along / mag > np.cos(np.radians(max_angle_deg)), along, 0)
    best = score.max(1)
    # local maxima (plateau-safe: >= left, > right), strong enough, not on the window ends
    inner = np.zeros_like(score, bool)
    inner[:, 1:-1] = (score[:, 1:-1] >= score[:, :-2]) & (score[:, 1:-1] > score[:, 2:])
    peak = inner & (score > min_mag) & (score >= rel_peak * best[:, None])
    dist = np.where(peak, np.abs(ks)[None], np.inf)
    order = np.argsort(dist, 1)
    j, j2 = order[:, 0], order[:, 1]
    d1, d2 = dist[np.arange(m), j], dist[np.arange(m), j2]
    valid = np.isfinite(d1) & ~(d2 - d1 < tie_px)
    # sub-pixel parabola on the chosen peak
    jj = np.clip(j, 1, len(ks) - 2)
    a, b, c = score[np.arange(m), jj - 1], score[np.arange(m), jj], score[np.arange(m), jj + 1]
    den = a - 2 * b + c
    off = np.where(np.abs(den) > 1e-9, 0.5 * (a - c) / np.where(np.abs(den) > 1e-9, den, 1.0), 0.0)
    k = ks[jj] + np.clip(off, -0.5, 0.5) * step
    return uv + k[:, None] * n, valid
