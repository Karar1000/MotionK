"""Houdini transform-node parameters (SRT order, XYZ rotation, pivot) from 4x4 row matrices.

Houdini buildTransform with row vectors: M = T(-p) . S(s) . Rx . Ry . Rz . T(p + t)
=> world = s * Rw @ (X - p) + p + t with Rw = (Rx Ry Rz)_row^T = Rz Ry Rx (column form),
   i.e. scipy Rotation.from_euler('xyz', [rx, ry, rz], degrees=True).
"""
import numpy as np
from scipy.spatial.transform import Rotation


def build(t, r, s, p):
    """Reference implementation (same as hou.hmath.buildTransform srt/xyz, uniform scale)."""
    M = np.eye(4); M[3, :3] = -np.asarray(p)
    S = np.diag([s, s, s, 1.0])
    Rm = np.eye(4); Rm[:3, :3] = Rotation.from_euler('xyz', r, degrees=True).as_matrix().T
    T = np.eye(4); T[3, :3] = np.asarray(p) + np.asarray(t)
    return M @ S @ Rm @ T


def params_from_rows(M, pivot, prev_r=None):
    """4x4 row matrix (uniform scale) + fixed pivot -> dict(tx..rz, scale).
    prev_r: previous frame's (rx,ry,rz) to keep Euler angles continuous."""
    M = np.asarray(M, float)
    A = M[:3, :3].T
    s = float(np.cbrt(np.linalg.det(A)))
    Rw = A / s
    U, _, Vt = np.linalg.svd(Rw); Rw = U @ Vt
    tw = M[3, :3]
    p = np.asarray(pivot, float)
    t = tw + s * Rw @ p - p
    e = Rotation.from_matrix(Rw).as_euler('xyz', degrees=True)
    if prev_r is not None:
        # the other XYZ solution: (rx+180, 180-ry, rz+180); pick the closest, then unwrap 360s
        alt = np.array([e[0] + 180, 180 - e[1], e[2] + 180])
        cands = [e, alt]
        best = None
        for c in cands:
            c = c + 360 * np.round((np.asarray(prev_r) - c) / 360)
            d = np.abs(c - prev_r).sum()
            if best is None or d < best[0]:
                best = (d, c)
        e = best[1]
    return dict(tx=float(t[0]), ty=float(t[1]), tz=float(t[2]),
                rx=float(e[0]), ry=float(e[1]), rz=float(e[2]), scale=s)


def to_houdini_keys(mats, pivots):
    """mats: (F,4,4) row matrices; pivots: (F,3) or (3,). Returns dict of per-frame lists."""
    pivots = np.broadcast_to(np.asarray(pivots, float), (len(mats), 3))
    out = {k: [] for k in ('tx', 'ty', 'tz', 'rx', 'ry', 'rz', 'scale', 'px', 'py', 'pz')}
    prev = None
    for M, p in zip(mats, pivots):
        d = params_from_rows(M, p, prev)
        prev = np.array([d['rx'], d['ry'], d['rz']])
        for k, v in d.items():
            out[k].append(v)
        out['px'].append(float(p[0])); out['py'].append(float(p[1])); out['pz'].append(float(p[2]))
        err = np.abs(build((d['tx'], d['ty'], d['tz']), prev, d['scale'], p) - M).max()
        assert err < 1e-6, f'houdini param round trip failed ({err})'
    return out
