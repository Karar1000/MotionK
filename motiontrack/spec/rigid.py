"""3D solver output <-> MotionK spec.

`from_motion_io` turns a `motiontrack/1` motion file (per-frame 4x4 object->world matrices in row-vector
convention, plus the camera) into a spec document: one `object3d` entity per object with translation (vec3),
rotation (unit quaternion, sign-continuous) and scale channels, all as measured dense samples, and a `camera`
entity. `to_world_rows` rebuilds the matrices; the round trip is exact to floating-point rounding, so every
exporter that reads the spec gives the same keys as one that reads the solver output directly.
"""
import numpy as np

from .io import new_doc, arr


def quat_from_matrix(R):
    """Unit quaternion [x, y, z, w] of a 3x3 rotation (column-vector convention), Shepperd's method."""
    R = np.asarray(R, np.float64)
    tr = np.trace(R)
    if tr > 0:
        s = np.sqrt(tr + 1.0) * 2
        q = [(R[2, 1] - R[1, 2]) / s, (R[0, 2] - R[2, 0]) / s, (R[1, 0] - R[0, 1]) / s, 0.25 * s]
    elif R[0, 0] > R[1, 1] and R[0, 0] > R[2, 2]:
        s = np.sqrt(1.0 + R[0, 0] - R[1, 1] - R[2, 2]) * 2
        q = [0.25 * s, (R[0, 1] + R[1, 0]) / s, (R[0, 2] + R[2, 0]) / s, (R[2, 1] - R[1, 2]) / s]
    elif R[1, 1] > R[2, 2]:
        s = np.sqrt(1.0 + R[1, 1] - R[0, 0] - R[2, 2]) * 2
        q = [(R[0, 1] + R[1, 0]) / s, 0.25 * s, (R[1, 2] + R[2, 1]) / s, (R[0, 2] - R[2, 0]) / s]
    else:
        s = np.sqrt(1.0 + R[2, 2] - R[0, 0] - R[1, 1]) * 2
        q = [(R[0, 2] + R[2, 0]) / s, (R[1, 2] + R[2, 1]) / s, 0.25 * s, (R[1, 0] - R[0, 1]) / s]
    q = np.array(q)
    return q / np.linalg.norm(q)


def matrix_from_quat(q):
    x, y, z, w = np.asarray(q, np.float64) / np.linalg.norm(q)
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def continuous(qs):
    """Flip quaternion signs so consecutive samples are on the same hemisphere (no 360-degree jumps)."""
    qs = np.array(qs, np.float64)
    for i in range(1, len(qs)):
        if qs[i] @ qs[i - 1] < 0:
            qs[i] = -qs[i]
    return qs


def decompose_rows(M):
    """Row-vector 4x4 (uniform scale) -> (translation (3,), quaternion (4,), scale)."""
    M = np.asarray(M, np.float64).reshape(4, 4)
    A = M[:3, :3].T                                   # column-vector linear part = s R
    s = float(np.cbrt(np.linalg.det(A)))
    return M[3, :3].copy(), quat_from_matrix(A / s), s


def compose_rows(t, q, s):
    M = np.eye(4)
    M[:3, :3] = (s * matrix_from_quat(q)).T
    M[3, :3] = t
    return M


_CV_TO_GL = np.diag([1.0, -1.0, -1.0])               # OpenCV camera axes (x right, y down, z fwd) -> GL (-z fwd, y up)


def from_motion_io(mt, generator='MotionK', method='MotionK model-based solve', source=None):
    """`motiontrack/1` dict (motion_io.load) -> spec document."""
    frames = np.asarray(mt['frames'], np.float64)
    fps = float(mt['fps'])
    t = (frames - frames[0]) / fps
    doc = new_doc(generator, rate=fps, source=source or {'kind': 'solver'})
    doc['clock']['frame_offset'] = float(frames[0])
    doc['clock']['duration'] = float(t[-1]) if len(t) else 0.0
    doc['spaces'] = {'world': {'kind': 'world3d', 'up_axis': 'Y', 'meters_per_unit': 1.0}}
    prov = {'origin': 'measured', 'method': method}
    quality = {}
    for name, ob in mt['objects'].items():
        rows = np.asarray(ob['world_rows'], np.float64).reshape(-1, 16)
        parts = [decompose_rows(r) for r in rows]
        tr = np.array([p[0] for p in parts]); q = continuous([p[1] for p in parts]); sc = np.array([p[2] for p in parts])
        doc['entities'][name] = {'kind': 'object3d', 'space': 'world', 'name': name,
                                 'ref': {'motiontrack_model': ob.get('model', 'rigid3d')}}
        for prop, typ, unit, vals in (('translation', 'vec3', 'm', tr), ('rotation', 'quat', '1', q),
                                      ('scale', 'scalar', '1', sc)):
            doc['channels'].append({'id': f'{name}.{prop}', 'target': name, 'property': prop, 'type': typ,
                                    'unit': unit, 'samples': {'t': t.copy(), 'v': vals.reshape(-1).copy()},
                                    'provenance': dict(prov)})
        if ob.get('quality'):
            quality[name] = ob['quality']
    cam = mt.get('camera') or {}
    if cam.get('K') is not None and cam.get('R_wc') is not None:
        K = np.asarray(cam['K'], np.float64).reshape(3, 3)
        R_wc = np.asarray(cam['R_wc'], np.float64).reshape(3, 3); t_wc = np.asarray(cam['t_wc'], np.float64)
        R_cw = R_wc.T
        C = -R_cw @ t_wc
        doc['entities']['camera'] = {
            'kind': 'camera', 'space': 'world', 'name': 'camera',
            'lens': {'projection': 'perspective', 'image_px': [int(cam['W']), int(cam['H'])],
                     'fx': float(K[0, 0]), 'fy': float(K[1, 1]), 'cx': float(K[0, 2]), 'cy': float(K[1, 2])}}
        qc = quat_from_matrix(R_cw @ _CV_TO_GL)
        for prop, typ, unit, vals in (('translation', 'vec3', 'm', C), ('rotation', 'quat', '1', qc)):
            doc['channels'].append({'id': f'camera.{prop}', 'target': 'camera', 'property': prop, 'type': typ,
                                    'unit': unit, 'samples': {'t': t[:1].copy(), 'v': np.asarray(vals).reshape(-1)},
                                    'provenance': {'origin': 'declared', 'method': 'camera given by the shot setup, not solved'}})
    if quality:
        doc['quality'] = {'per_entity': quality}
    return doc


def channel(doc, cid):
    for c in doc['channels']:
        if c['id'] == cid:
            return c
    raise KeyError(cid)


def to_world_rows(doc, name):
    """Spec document -> (F, 4, 4) row-vector object->world matrices of one object3d entity (sample times)."""
    tr = arr(channel(doc, f'{name}.translation')['samples']['v']).reshape(-1, 3)
    q = arr(channel(doc, f'{name}.rotation')['samples']['v']).reshape(-1, 4)
    sc = channel(doc, f'{name}.scale')
    sc = arr(sc['samples']['v']).reshape(-1, 3 if sc['type'] == 'vec3' else 1)     # per axis, or uniform
    return np.array([compose_rows(a, b, c) for a, b, c in zip(tr, q, sc)])
