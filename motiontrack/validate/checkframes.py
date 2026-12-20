"""Close-up check sheets: for chosen frames, 3x crops of each part's two tips and both long edges at
mid-length, with our mesh ray-cast AT 3x (exact sub-pixel outline, not an upscaled mask) over their upscaled frame.
  red    = our outline
  yellow = our inner feature lines (creases, shoulders, tenon edges)
Slip shows as red/yellow lines sitting off the visible edges of the wood.
"""
import os
import numpy as np
import cv2

from motiontrack.camera import rodrigues
from motiontrack.mesh import raymap, feature_lines
from motiontrack.render import outline
from motiontrack.validate.shape_diff import part_axes


def crop_K(K, x0, y0, up):
    Kc = K.copy()
    Kc[0, 0] *= up; Kc[1, 1] *= up
    Kc[0, 2] = (K[0, 2] - x0 + 0.5) * up - 0.5
    Kc[1, 2] = (K[1, 2] - y0 + 0.5) * up - 0.5
    return Kc


def region_points(ob):
    c, A = part_axes(ob.V_rest)
    q = (ob.V_rest - c) @ A[0]
    lo, hi = q.min(), q.max()
    s = (q - lo) / (hi - lo)
    return {'end A': ob.V_rest[s < 0.04], 'middle': ob.V_rest[np.abs(s - 0.5) < 0.04], 'end B': ob.V_rest[s > 0.96]}


def draw_crop(rgb, ob, K, rv, tv, cx, cy, cw, ch, up):
    H, W = rgb.shape[:2]
    x0 = int(np.clip(round(cx - cw / 2), 0, W - cw)); y0 = int(np.clip(round(cy - ch / 2), 0, H - ch))
    img = cv2.resize(rgb[y0:y0 + ch, x0:x0 + cw], (cw * up, ch * up), interpolation=cv2.INTER_CUBIC)
    Kc = crop_K(K, x0, y0, up)
    rm = raymap(ob, Kc, rv, tv, cw * up, ch * up)
    m = rm['hit'].astype(np.uint8) * 255
    fl = feature_lines(rm, 25.0) > 0
    fl &= cv2.erode(rm['hit'].astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    out = img.copy()
    out[fl] = (255, 220, 40)
    out[outline(m, 1) > 0] = (255, 25, 35)
    cv2.putText(out, f'{x0},{y0}', (6, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
    return out


def check_sheets(cam, objs, results, rgb, frames, check, out_dir, cw=160, ch=90, up=3):
    os.makedirs(out_dir, exist_ok=True)
    paths = []
    regs = {ob.name: region_points(ob) for ob in objs}
    for f in check:
        if f not in frames:
            continue
        i = frames.index(f)
        rows = []
        for ob in objs:
            r = results[ob.name]
            Rc = rodrigues(r['rv'][i])
            row = []
            pj = lambda X: (lambda Xc: Xc[:, :2] / Xc[:, 2:3] * [cam.K[i, 0, 0], cam.K[i, 1, 1]] +
                            [cam.K[i, 0, 2], cam.K[i, 1, 2]])(ob.scale * X @ Rc.T + r['tv'][i])
            ua, ub, um = pj(regs[ob.name]['end A']), pj(regs[ob.name]['end B']), pj(regs[ob.name]['middle'])
            ax = np.median(ub, 0) - np.median(ua, 0); ax /= np.linalg.norm(ax) + 1e-9
            pe = np.array([-ax[1], ax[0]])
            q = (um - um.mean(0)) @ pe
            spots = [('end A', ua[np.argmin(ua @ ax)]), ('edge 1 mid', um[np.argmin(q)]),
                     ('edge 2 mid', um[np.argmax(q)]), ('end B', ub[np.argmax(ub @ ax)])]
            for name, (cx, cy) in spots:
                tile = draw_crop(rgb[i], ob, cam.K[i], r['rv'][i], r['tv'][i], cx, cy, cw, ch, up)
                cv2.putText(tile, f'{ob.name} {name}', (6, ch * up - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                            (255, 255, 255), 1)
                row.append(tile)
            rows.append(np.concatenate(row, 1))
        sheet = np.concatenate(rows, 0)
        p = os.path.join(out_dir, f'check_{f:04d}.jpg')
        cv2.imwrite(p, sheet[:, :, ::-1], [cv2.IMWRITE_JPEG_QUALITY, 92])
        # full frame, thin outline at native res
        full = rgb[i].copy()
        for ob in objs:
            r = results[ob.name]
            m = ob.mask(cam.K[i], r['rv'][i], r['tv'][i], cam.W, cam.H)
            full[outline(m, 1) > 0] = (255, 25, 35)
        cv2.putText(full, f'{f}', (20, 50), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (255, 255, 255), 3)
        p2 = os.path.join(out_dir, f'full_{f:04d}.jpg')
        cv2.imwrite(p2, full[:, :, ::-1], [cv2.IMWRITE_JPEG_QUALITY, 92])
        paths += [p, p2]
    return paths
