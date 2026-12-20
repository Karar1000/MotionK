"""Camera-move export (H2): the objects stay still at their pose of a reference frame and the
camera moves so every frame looks the same as the solved object motion.

For each object o and frame f the solved pose is Xc = s Rc_o(f) X + t_o(f). With the object fixed
in the world at (Rw_o, tw_o) = its world pose at the reference frame, the camera must satisfy
  R'_wc(f) = Rc_o(f) Rw_o^T ,   t'_wc(f) = t_o(f) - R'_wc(f) tw_o .
Each object gives an estimate; they are averaged (they agree when the camera-move test passes).
"""
import numpy as np
from ..camera import rodrigues

_D = np.diag([1.0, -1.0, -1.0])


def _mean_rot(Rs):
    U, _, Vt = np.linalg.svd(np.sum(Rs, 0))
    R = U @ Vt
    if np.linalg.det(R) < 0:
        U[:, -1] *= -1
        R = U @ Vt
    return R


def camera_move(cam, solved, ref):
    """cam: Camera (original, static); solved: {name: (rv (F,3), tv (F,3), scale)}; ref: frame index.
    Returns camera->world row matrices (F,4,4) for a GL/Houdini camera, and the per-object world
    row matrices (4,4) they stay at."""
    F = len(next(iter(solved.values()))[0])
    statics = {}
    Rw, tw = {}, {}
    for name, (rv, tv, s) in solved.items():
        Rc = rodrigues(rv[ref])
        Rw[name] = cam.R_wc[ref].T @ Rc
        tw[name] = cam.R_wc[ref].T @ (tv[ref] - cam.t_wc[ref])
        statics[name] = cam.world_rows(ref, rv[ref], tv[ref], s)
    rows = np.zeros((F, 4, 4))
    for f in range(F):
        Rs, ts = [], []
        for name, (rv, tv, s) in solved.items():
            R_ = rodrigues(rv[f]) @ Rw[name].T
            Rs.append(R_)
        Rm = _mean_rot(np.array(Rs))
        for name, (rv, tv, s) in solved.items():
            ts.append(tv[f] - Rm @ tw[name])
        tm = np.mean(ts, 0)
        Rcw = Rm.T @ _D            # GL camera->world rotation (column form)
        tcw = -Rm.T @ tm
        M = np.eye(4)
        M[:3, :3] = Rcw.T
        M[3, :3] = tcw
        rows[f] = M
    return rows, statics
