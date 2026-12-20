"""Regression tests for MeshObject.raycast and silhouette when all probe rays miss."""
import os
import sys

import numpy as np
import trimesh

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from motiontrack.mesh import MeshObject


def test_raycast_all_miss_and_hit():
    tm = trimesh.creation.box(extents=(0.2, 0.2, 0.2))
    ob = MeshObject('box', np.asarray(tm.vertices, np.float64), np.asarray(tm.faces, np.int64), scale=1.0)
    K = np.array([[500.0, 0.0, 160.0], [0.0, 500.0, 90.0], [0.0, 0.0, 1.0]])
    rvec = np.zeros(3)
    tvec = np.array([0.0, 0.0, 2.0])

    # All rays miss (far outside the projected box)
    X_miss, N_miss = ob.raycast(K, rvec, tvec, np.array([[0.0, 0.0], [319.0, 179.0]]))
    assert X_miss.shape == (2, 3) and np.all(np.isnan(X_miss))
    assert N_miss.shape == (2, 3) and np.all(np.isnan(N_miss))

    # Center ray hits the front face at z = -0.1 in camera-facing object space (z = +0.1 or -0.1)
    X_hit, N_hit = ob.raycast(K, rvec, tvec, np.array([[160.0, 90.0]]))
    assert X_hit.shape == (1, 3) and np.all(np.isfinite(X_hit))
    assert abs(abs(X_hit[0, 2]) - 0.1) < 1e-4

    # Silhouette probes 1 px outside a convex box (all probes miss -> previously raised ValueError without embreex)
    uniq, uv = ob.silhouette(K, rvec, tvec, 320, 180)
    assert len(uniq) > 0 and uv.shape == (len(uniq), 2)
