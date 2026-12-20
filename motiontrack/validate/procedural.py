"""Procedural test mesh for MotionK synthetic accuracy validation.

Generates a watertight bevelled bar (chair-leg-like plank) aligned along the Y axis
with flat faces, sharp bevel creases (asymmetric in X so 6DoF spin is unambiguous),
a flat chamfered base, and a smooth curved rounded top end.

    python -m motiontrack.validate.procedural [out_path]
"""
import os
import sys
import numpy as np
import trimesh


def _chamfered_rect_ring(hx, hz, c_pos_x, c_neg_x, n_edge=4, n_bevel=2):
    """2D CCW cross-section ring (M, 2) in (x, z) with flat faces and asymmetric bevels."""
    # 8 corners of a chamfered rectangle in CCW order around +Y (looking from +Y down: x right, z down -> CCW in (x, z))
    cxp = min(c_pos_x, 0.45 * hx, 0.45 * hz)
    cxn = min(c_neg_x, 0.45 * hx, 0.45 * hz)
    corners = [
        (hx - cxp,  hz),
        (hx,        hz - cxp),
        (hx,       -hz + cxp),
        (hx - cxp, -hz),
        (-hx + cxn, -hz),
        (-hx,      -hz + cxn),
        (-hx,       hz - cxn),
        (-hx + cxn,  hz),
    ]
    # Alternate long flat edges (0->1 is bevel, 1->2 is flat, ...)
    # Segment 0: (+hx-cxp, +hz) -> (+hx, +hz-cxp)  [bevel]
    # Segment 1: (+hx, +hz-cxp) -> (+hx, -hz+cxp)  [flat +X]
    # Segment 2: (+hx, -hz+cxp) -> (+hx-cxp, -hz)  [bevel]
    # Segment 3: (+hx-cxp, -hz) -> (-hx+cxn, -hz)  [flat -Z]
    # Segment 4: (-hx+cxn, -hz) -> (-hx, -hz+cxn)  [bevel]
    # Segment 5: (-hx, -hz+cxn) -> (-hx, +hz-cxn)  [flat -X]
    # Segment 6: (-hx, +hz-cxn) -> (-hx+cxn, +hz)  [bevel]
    # Segment 7: (-hx+cxn, +hz) -> (+hx-cxp, +hz)  [flat +Z]
    pts = []
    for idx in range(8):
        p0 = np.array(corners[idx], dtype=np.float64)
        p1 = np.array(corners[(idx + 1) % 8], dtype=np.float64)
        n = n_bevel if idx % 2 == 0 else n_edge
        for k in range(n):
            t = k / n
            pts.append((1.0 - t) * p0 + t * p1)
    return np.asarray(pts, dtype=np.float64)


def make_procedural_bar(length=0.36, width=0.08, depth=0.046):
    """Build a watertight bevelled bar aligned along Y with a curved top end.

    Returns a trimesh.Trimesh in meters, centered near the origin.
    """
    hx0 = width * 0.5
    hz0 = depth * 0.5
    y_bot = -0.5 * length
    y_bevel_bot = y_bot + 0.008
    y_dome_start = 0.5 * length - 0.065
    dome_h = 0.5 * length - y_dome_start

    # Longitudinal profile: (y, scale_x, scale_z, c_pos_x, c_neg_x)
    # Asymmetric chamfers (+X smaller bevel, -X wider bevel) + slight taper along Y
    # ensure sharp creases, flat faces, and unambiguous 6DoF orientation.
    profiles = []

    # Flat bottom face -> bottom chamfer
    profiles.append((y_bot, 0.86, 0.86, 0.006, 0.013))
    profiles.append((y_bevel_bot, 1.00, 1.00, 0.007, 0.016))

    # Main straight/slightly-tapered shaft with flat faces and crisp bevel creases
    n_shaft = 22
    for i in range(1, n_shaft + 1):
        u = i / n_shaft
        y = y_bevel_bot + u * (y_dome_start - y_bevel_bot)
        # Subtle taper + gentle shoulder notch on -X side via chamfer variation
        sx = 1.0 - 0.06 * u
        sz = 1.0 - 0.04 * u
        cp = 0.007
        cn = 0.016 - 0.003 * u
        profiles.append((y, sx, sz, cp, cn))

    # Smooth curved rounded end (elliptical dome cap)
    n_dome = 12
    sx_top, sz_top = profiles[-1][1], profiles[-1][2]
    for i in range(1, n_dome):
        theta = (i / n_dome) * (0.5 * np.pi)
        y = y_dome_start + dome_h * np.sin(theta)
        c = np.cos(theta)
        # Keep the dome smoothly curved in X and Z, blending chamfers proportionally
        sx = max(sx_top * c, 1e-3)
        sz = max(sz_top * c, 1e-3)
        cp = 0.007 * c
        cn = 0.013 * c
        profiles.append((y, sx, sz, cp, cn))

    rings = []
    for y, sx, sz, cp, cn in profiles:
        r2 = _chamfered_rect_ring(hx0 * sx, hz0 * sz, cp, cn, n_edge=4, n_bevel=2)
        ring3 = np.column_stack([r2[:, 0], np.full(len(r2), y), r2[:, 1]])
        rings.append(ring3)

    m = len(rings[0])
    n_rings = len(rings)

    verts = [r for r in rings]
    # Bottom and top pole vertices
    bot_center_idx = n_rings * m
    top_center_idx = n_rings * m + 1
    verts.append(np.array([[0.0, y_bot, 0.0], [0.0, y_dome_start + dome_h, 0.0]]))
    V = np.vstack(verts)

    faces = []
    # Side quads split into triangles
    for r in range(n_rings - 1):
        base0 = r * m
        base1 = (r + 1) * m
        for j in range(m):
            jn = (j + 1) % m
            v00 = base0 + j
            v01 = base0 + jn
            v10 = base1 + j
            v11 = base1 + jn
            faces.append((v00, v10, v11))
            faces.append((v00, v11, v01))

    # Bottom cap fan
    for j in range(m):
        jn = (j + 1) % m
        faces.append((bot_center_idx, j, jn))

    # Top dome cap fan
    last_base = (n_rings - 1) * m
    for j in range(m):
        jn = (j + 1) % m
        faces.append((top_center_idx, last_base + jn, last_base + j))

    F = np.asarray(faces, dtype=np.int64)
    tm = trimesh.Trimesh(vertices=V, faces=F, process=True)
    trimesh.repair.fix_normals(tm)
    return tm


def write_obj(tm, path):
    """Write a trimesh to a minimal OBJ file (v + f) compatible with motiontrack.mesh.load_obj."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, 'w') as fh:
        fh.write('# Procedural bevelled bar test mesh (MotionK P4)\n')
        for x, y, z in tm.vertices:
            fh.write(f'v {x:.6f} {y:.6f} {z:.6f}\n')
        for a, b, c in tm.faces:
            fh.write(f'f {a + 1} {b + 1} {c + 1}\n')


if __name__ == '__main__':
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.normpath(
        os.path.join(os.path.dirname(__file__), '..', '..', 'tests', 'assets', 'procedural_bar.obj')
    )
    mesh = make_procedural_bar()
    write_obj(mesh, out)
    print(f'wrote {out}: {len(mesh.vertices)} verts, {len(mesh.faces)} faces, watertight={mesh.is_watertight}')
