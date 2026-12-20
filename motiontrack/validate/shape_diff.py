"""Shape differences between our mesh and the filmed object, read off the solved poses.

For every frame, each outline vertex of our posed mesh is matched to the nearest point on the
filmed outline, and the signed gap is measured along the filmed outline's outward normal:
  + : their outline lies OUTSIDE ours (their part is bigger / sticks out there)
  - : their outline lies INSIDE ours (ours is bigger there)
Gaps are grouped by where they sit on the part: which face the outline vertex belongs to
(end, edge, face) and how far along the part's length. A region whose gap keeps the same sign
over many frames is a shape difference, not a pose error (a pose error moves from frame to
frame and changes sign across opposite sides).
"""
import numpy as np
import cv2
from scipy.spatial import cKDTree

from motiontrack.camera import rodrigues
from motiontrack.segment import contour_samples


def part_axes(V):
    c = V.mean(0)
    _, _, Vt = np.linalg.svd(V - c, full_matrices=False)
    return c, Vt  # rows: long, mid, short


def region_labels(mesh, nbins=10):
    """Per-vertex (face label, length bin) in the object's own frame."""
    V, N = mesh.V_rest, mesh.N
    c, A = part_axes(V)
    q = (V - c) @ A.T
    s = (q[:, 0] - q[:, 0].min()) / max(np.ptp(q[:, 0]), 1e-9)
    n = N @ A.T
    ax = np.argmax(np.abs(n), 1)
    sg = np.sign(n[np.arange(len(n)), ax])
    names = {(0, 1): 'end B', (0, -1): 'end A', (1, 1): 'edge +', (1, -1): 'edge -',
             (2, 1): 'face +', (2, -1): 'face -'}
    lab = np.array([names[(a, int(g) if g != 0 else 1)] for a, g in zip(ax, sg)])
    b = np.minimum((s * nbins).astype(int), nbins - 1)
    return lab, b, s


def shape_differences(cam, objs, results, masks, frames, min_px=1.5, consistency=0.6, gate=150.0,
                      min_frames=8, nbins=10):
    W, H = cam.W, cam.H
    report = {}
    for j, ob in enumerate(objs):
        r = results[ob.name]
        lab, b, s = region_labels(ob, nbins)
        per = {}   # region -> list of (frame, median gap px, median gap mm)
        for i, f in enumerate(frames):
            P, Nn = contour_samples(masks[j, i])
            if len(P) < 20:
                continue
            vi, uv = ob.rim(cam.K[i], r['rv'][i], r['tv'][i], W, H)
            inb = (uv[:, 0] > 6) & (uv[:, 0] < W - 7) & (uv[:, 1] > 6) & (uv[:, 1] < H - 7)
            vi, uv = vi[inb], uv[inb]
            if len(vi) < 20:
                continue
            d, k = cKDTree(P).query(uv)
            ok = d < gate
            vi, uv, k = vi[ok], uv[ok], k[ok]
            gap = ((P[k] - uv) * Nn[k]).sum(1)
            Rc = rodrigues(r['rv'][i])
            z = (ob.scale * ob.V[vi] @ Rc.T + r['tv'][i])[:, 2]
            mm = gap * z / cam.K[i, 0, 0] / ob.scale * 1000.0   # size on OUR model, in model mm
            keys = list(zip(lab[vi], b[vi]))
            groups = {}
            for t, key in enumerate(keys):
                groups.setdefault(key, []).append(t)
            for key, idx in groups.items():
                if len(idx) < 6:
                    continue
                idx = np.array(idx)
                per.setdefault(key, []).append((f, float(np.median(gap[idx])), float(np.median(mm[idx]))))
        rows = []
        for (face, bin_), lst in per.items():
            if len(lst) < min_frames:
                continue
            g = np.array([x[1] for x in lst]); m = np.array([x[2] for x in lst]); fr = np.array([x[0] for x in lst])
            med = float(np.median(g))
            same = float(np.mean(np.sign(g) == np.sign(med)) if med != 0 else 0)
            big = float(np.mean(np.abs(g) > min_px))
            if abs(med) < min_px or same < consistency or big < 0.5:
                continue
            top = fr[np.argsort(-np.abs(g))[:3]].tolist()
            rows.append(dict(face=face, along=f'{bin_ * 100 // nbins}-{(bin_ + 1) * 100 // nbins}%',
                             gap_px_median=round(med, 2), gap_mm_model=round(float(np.median(m)), 2),
                             theirs='bigger' if med > 0 else 'smaller', consistent_frac=round(same, 2),
                             seen_in=len(lst), frame_range=[int(fr.min()), int(fr.max())],
                             clearest_frames=[int(x) for x in top]))
        rows.sort(key=lambda x: -abs(x['gap_px_median']))
        report[ob.name] = rows
    return report


def describe(report, part_names=None):
    lines = []
    for name, rows in report.items():
        nm = (part_names or {}).get(name, name)
        if not rows:
            lines.append(f'{nm}: no consistent outline difference above threshold')
            continue
        for r in rows:
            lines.append(f"{nm} {r['face']} at {r['along']} of its length: theirs is {r['theirs']} by "
                         f"{abs(r['gap_px_median']):.1f}px (~{abs(r['gap_mm_model']):.1f} mm on our model), "
                         f"same sign in {r['consistent_frac'] * 100:.0f}% of {r['seen_in']} frames; clearest at "
                         f"{', '.join(map(str, r['clearest_frames']))}")
    return lines
