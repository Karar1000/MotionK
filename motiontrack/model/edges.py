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


def crease_samples(obj, K, rvec, t, W, H, down=2, step=3, angle_deg=25.0, border=6):
    """Points on the model's inner feature lines at the current pose.
    Returns rest-space points (n,3) and their 2D across-line directions (n,2) in full-res pixels."""
    w, h = W // down, H // down
    Kd = K.copy()
    Kd[0, 0] /= down; Kd[1, 1] /= down
    Kd[0, 2] = (K[0, 2] + 0.5) / down - 0.5
    Kd[1, 2] = (K[1, 2] + 0.5) / down - 0.5
    rm = raymap(obj, Kd, rvec, t, w, h)
    if not rm['hit'].any():
        return np.zeros((0, 3)), np.zeros((0, 2))
    fl = feature_lines(rm, angle_deg) > 0
    inner = cv2.erode(rm['hit'].astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    fl &= inner
    ys, xs = np.nonzero(fl)
    keep = ((xs + 2 * ys) % step) == 0
    xs, ys = xs[keep], ys[keep]
    ok = (xs > border // down) & (xs < w - border // down) & (ys > border // down) & (ys < h - border // down)
    xs, ys = xs[ok], ys[ok]
    if not len(xs):
        return np.zeros((0, 3)), np.zeros((0, 2))
    # across-line direction from the gradient of a shading proxy (camera-space normal)
    nz = rm['n'][..., 0] * 0.3 + rm['n'][..., 1] * 0.5 - rm['n'][..., 2]
    nz = np.where(rm['hit'], nz, 0).astype(np.float32)
    nz = cv2.GaussianBlur(nz, (0, 0), 1.2)
    gx = cv2.Sobel(nz, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(nz, cv2.CV_32F, 0, 1, ksize=3)
    d = np.c_[gx[ys, xs], gy[ys, xs]]
    nrm = np.linalg.norm(d, axis=1)
    good = nrm > 1e-4
    xs, ys, d = xs[good], ys[good], d[good] / nrm[good, None]
    tri = rm['tri'][ys, xs]
    loc = rm['X'][ys, xs]
    Xr = obj.rest_of(loc, tri)
    return Xr, d


def _bilinear(img, x, y):
    return cv2.remap(img, x.astype(np.float32), y.astype(np.float32), cv2.INTER_LINEAR,
                     borderMode=cv2.BORDER_CONSTANT, borderValue=0)


def match_edges(uv, n, gx, gy, search=8.0, step=0.5, max_angle_deg=30.0, min_mag=2.0):
    """For each projected model edge point uv (m,2) with unit normal n (m,2), find the strongest
    image edge along the normal within +-search px whose gradient is aligned with the normal.
    Returns c (m,2) matched points and valid (m,) bool."""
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
