"""A focal-length hint from the scene's straight lines (P21), for shots whose tracks barely pin the lens.

The camera solve finds the focal length itself and says how tightly the tracks pin it. When it reports
'inferred' (a nearly still tripod, very little depth), pass this estimate as solve_camera(focal_prior=...).
Two vanishing points v1, v2 of directions at a right angle give f^2 = -(v1 - p).(v2 - p), with p the image
centre, so rooms, furniture and buildings work. Good tracks override the hint.
"""
import math

import cv2
import numpy as np


def _segments(img, min_len):
    lsd = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD)
    seg = lsd.detect(img)[0]
    if seg is None:
        return np.zeros((0, 4))
    seg = seg.reshape(-1, 4)
    L = np.hypot(seg[:, 2] - seg[:, 0], seg[:, 3] - seg[:, 1])
    return seg[L >= min_len]


def _vps(seg, n_vp=3, iters=1500, tol_deg=1.0, rng=None):
    """Up to n_vp vanishing points by sequential RANSAC on line segments (homogeneous, may be at infinity)."""
    rng = rng or np.random.default_rng(0)
    lines = np.cross(np.c_[seg[:, :2], np.ones(len(seg))], np.c_[seg[:, 2:], np.ones(len(seg))])
    mids = (seg[:, :2] + seg[:, 2:]) / 2
    dirs = seg[:, 2:] - seg[:, :2]
    w = np.linalg.norm(dirs, axis=1)
    dirs = dirs / w[:, None]
    left = np.ones(len(seg), bool)
    tol = math.sin(math.radians(tol_deg))
    out = []
    for _ in range(n_vp):
        idx = np.where(left)[0]
        if len(idx) < 8:
            break
        i, j = rng.choice(idx, iters), rng.choice(idx, iters)
        v = np.cross(lines[i], lines[j])
        v = v[np.linalg.norm(v, axis=1) > 1e-12]
        if not len(v):
            break
        # angle between each segment and the direction from its midpoint to v (works for v at infinity)
        to = v[:, None, :2] - mids[None] * v[:, None, 2:]
        nrm = np.linalg.norm(to, axis=2)
        sin = np.abs(to[..., 0] * dirs[:, 1] - to[..., 1] * dirs[:, 0]) / np.maximum(nrm, 1e-12)
        inl = left & (nrm > 1e-9) & (sin < tol)
        inl = inl[int(np.argmax(inl @ w))]
        if inl.sum() < 8:
            break
        # least squares on the inlier lines, in centred, scaled pixels so the fit is well conditioned
        c, k = mids.mean(0), 1.0 / max(1.0, float(np.abs(mids - mids.mean(0)).max()))
        L = lines[inl] / np.linalg.norm(lines[inl, :2], axis=1, keepdims=True)
        L = np.c_[L[:, :2], (L[:, :2] @ c + L[:, 2]) * k]
        q = np.linalg.svd(L * w[inl, None])[2][-1]
        out.append((np.array([q[0] / k + c[0] * q[2], q[1] / k + c[1] * q[2], q[2]]), int(inl.sum())))
        left &= ~inl
    return out


def vanishing_focal(frames, W, H, n_frames=8, min_len_frac=0.03, log=print):
    """Focal from pairs of finite vanishing points, f^2 = -(v1 - p).(v2 - p), over a few frames.
    Non-orthogonal pairs give scattered values, so the estimate is the densest cluster in log f
    (a kernel mode), and sigma is its spread. Returns dict(f, sigma_log, n) or None."""
    p = np.array([W / 2 - 0.5, H / 2 - 0.5])
    picks = np.linspace(0, len(frames) - 1, min(n_frames, len(frames))).round().astype(int)
    cands = []
    for i in picks:
        img = frames[i] if frames[i].ndim == 2 else cv2.cvtColor(frames[i], cv2.COLOR_BGR2GRAY)
        seg = _segments(img, min_len_frac * max(W, H))
        if len(seg) < 20:
            continue
        vps = _vps(seg)
        fin = [v[:2] / v[2] for v, _ in vps if abs(v[2]) > 1e-9 and np.linalg.norm(v[:2] / v[2] - p) < 20 * max(W, H)]
        for a in range(len(fin)):
            for b in range(a + 1, len(fin)):
                f2 = -float((fin[a] - p) @ (fin[b] - p))
                if f2 > 0:
                    f = math.sqrt(f2)
                    if 0.2 * W < f < 10 * W:
                        cands.append(math.log(f))
    if len(cands) < 3:
        if log:
            log('  vanishing points: not enough orthogonal line families')
        return None
    c = np.array(cands)
    h = 0.03                                              # 3% kernel
    dens = np.array([np.exp(-0.5 * ((c - x) / h) ** 2).sum() for x in c])
    m = c[np.argmax(dens)]
    near = c[np.abs(c - m) < 3 * h]
    f = math.exp(float(np.median(near)))
    sigma = max(0.02, float(1.4826 * np.median(np.abs(near - np.median(near)))) * 2)
    if log:
        log(f'  vanishing points: {f:.1f}px ({math.degrees(2 * math.atan(W / 2 / f)):.2f} deg) '
            f'+-{100 * sigma:.1f}%, {len(near)} of {len(c)} pairs agree')
    return dict(f=f, sigma_log=sigma, n=len(near), n_pairs=len(c))
