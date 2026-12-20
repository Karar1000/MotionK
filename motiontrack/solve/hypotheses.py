"""Does the camera move, or do the objects?

Images only show motion relative to the camera. If two objects keep a CONSTANT pose relative to
each other for the whole shot, one rigid motion explains the footage: the camera moving around a
static pair (H2), or the pair moving together. If their relative pose changes, the objects move
independently (H1).

relative_pose_test fits one constant relative pose to the per-frame solutions and reports how
far (in pixels) that constant model lands from the per-frame solution, frame by frame.
"""
import numpy as np
from ..camera import rodrigues, rvec_of


def _mean_rotation(Rs):
    M = np.sum(Rs, 0)
    U, _, Vt = np.linalg.svd(M)
    R = U @ Vt
    if np.linalg.det(R) < 0:
        U[:, -1] *= -1
        R = U @ Vt
    return R


def relative_pose_test(K, a, b, Vb, frames=None):
    """a, b: dicts with R (F,3,3), t (F,3), s (scale) of two objects (object -> camera on s*X).
    Vb: (n,3) sample points of object b. Returns per-frame px deviation and the drift of the
    relative pose (deg, m)."""
    F = len(a['R'])
    frames = range(F) if frames is None else frames
    # relative pose of b in a's object frame: X_a = Rrel (s_b X_b) + trel   (a's space, metres)
    Rrel = np.array([a['R'][f].T @ b['R'][f] for f in range(F)])
    trel = np.array([a['R'][f].T @ (b['t'][f] - a['t'][f]) for f in range(F)])
    Rm = _mean_rotation(Rrel)
    tm = trel.mean(0)
    out = []
    for f in frames:
        # b predicted from a and the constant relative pose
        Rp = a['R'][f] @ Rm
        tp = a['R'][f] @ tm + a['t'][f]
        Xp = b['s'] * Vb @ Rp.T + tp
        Xs = b['s'] * Vb @ b['R'][f].T + b['t'][f]
        up = Xp[:, :2] / Xp[:, 2:3] * [K[f][0, 0], K[f][1, 1]]
        us = Xs[:, :2] / Xs[:, 2:3] * [K[f][0, 0], K[f][1, 1]]
        out.append(float(np.median(np.linalg.norm(up - us, axis=1))))
    rot_drift = [np.degrees(np.linalg.norm(rvec_of(Rm.T @ R))) for R in Rrel]
    pos_drift = np.linalg.norm(trel - tm, axis=1)
    return dict(px=out, rot_drift_deg=rot_drift, pos_drift_m=pos_drift.tolist(),
                px_median=float(np.median(out)), px_max=float(np.max(out)),
                rot_drift_max_deg=float(np.max(rot_drift)), pos_drift_max_mm=float(1000 * pos_drift.max()))
