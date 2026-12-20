"""Smooth motion: fit each part's solved per-frame poses with a cubic B-spline (knots every `step` frames),
robustly (Huber IRLS), so single-frame errors from noisy evidence (dust, occlusion) can't make the motion stutter.
Animated motion (keyframed CG, UI motion) is smooth; this is also the form the key exporters want."""
import numpy as np
from scipy.interpolate import make_lsq_spline
from ..camera import rodrigues, rvec_of


def spline_fit(y, step, w=None, iters=4, k=3, inner=None):
    F = len(y); x = np.arange(F, dtype=float)
    if inner is None:
        inner = np.arange(step, F - 1, step, dtype=float)
    t = np.r_[[0.0] * (k + 1), inner, [F - 1.0] * (k + 1)]
    w = np.ones(F) if w is None else w.copy()
    for _ in range(iters):
        s = make_lsq_spline(x, y, t, k=k, w=w)
        r = np.linalg.norm(y - s(x), axis=1); c = 1.4826 * np.median(r) + 1e-12
        w = 1.0 / np.maximum(1.0, r / (2.5 * c))          # Huber: down-weight outlier frames
    return s(x)

def adaptive_knots(lr, tv, w, slow_step=10.0, max_density=8.0, min_gap=1.5):
    """Knots spaced by how much the part moves: dense in fast swings, `slow_step` frames apart where it drifts slowly
    (where a short blip can only be noise). Speed comes from a first robust fit so bad frames can't fake motion."""
    F = len(lr)
    lr0 = spline_fit(lr, 3, w); t0 = spline_fit(tv, 3, w)
    sp = np.degrees(np.linalg.norm(np.gradient(lr0, axis=0), axis=1)) + 200 * np.linalg.norm(np.gradient(t0, axis=0), axis=1)
    dens = np.clip(sp / np.median(sp), 1.0, max_density)
    u = np.r_[0, np.cumsum(0.5 * (dens[1:] + dens[:-1]))]
    ks = np.interp(np.arange(slow_step, u[-1] - 0.5 * slow_step, slow_step), u, np.arange(F, dtype=float))
    out = []
    for kk in ks:
        if (not out or kk - out[-1] >= min_gap) and min_gap <= kk <= F - 1 - min_gap:
            out.append(kk)
    return np.array(out)


def smooth_poses(rv, tv, step, w=None, adaptive=False, inner=None):
    R = np.array([rodrigues(v) for v in rv]); m = len(R) // 2
    lr = np.array([rvec_of(Ri @ R[m].T) for Ri in R])
    if inner is None and adaptive:
        inner = adaptive_knots(lr, tv, w, slow_step=step)
    lr_s = spline_fit(lr, step, w, inner=inner); t_s = spline_fit(tv, step, w, inner=inner)
    rv_s = np.array([rvec_of(rodrigues(a) @ R[m]) for a in lr_s])
    return rv_s, t_s



def quality_weights(stats, trk_ok=1.5, sil_ok=1.0):
    """Per-frame trust from the solve's own fit: frames whose tracks/outline fit badly (dust, occlusion) get ~no say."""
    trk = np.nan_to_num(np.array([x.get('trk_med') if x.get('trk_med') is not None else 9.0 for x in stats], float), nan=9.0)
    sil = np.nan_to_num(np.array([x.get('sil_med') if x.get('sil_med') is not None else 9.0 for x in stats], float), nan=9.0)
    return 1.0 / (1.0 + np.maximum(trk / trk_ok, 1) ** 4 - 1 + np.maximum(sil / sil_ok, 1) ** 4 - 1)


def outline_trust(rag, clean=1.12, bad=1.30):
    """Trust from outline raggedness (see scene.outline_raggedness): 1 when clean, ~0 when dust/particles stick to it."""
    rag = np.asarray(rag, float)
    return np.clip((bad - rag) / (bad - clean), 0.0, 1.0) ** 2
