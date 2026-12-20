"""Detailed review frames for a solved shot: our silhouette (red) and our inner edges, i.e. creases
and face boundaries (yellow), drawn over their frame. Inner edges show slip and spin.

    python review.py configs/beat3.json --frames 138 150 165 180 195 205 216 [--size 1280 720]
    python review.py configs/beat3.json --sheet        (contact sheet of the 7 check frames)
"""
import os
import sys
import json
import argparse
import numpy as np
import cv2

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from motiontrack.camera import Camera                                 # noqa: E402
from motiontrack.mesh import load_obj, MeshObject, raymap, feature_lines   # noqa: E402
from motiontrack import motion_io                                     # noqa: E402

CHECK = [138, 150, 165, 180, 195, 205, 216]


def load(cfg_path):
    cfg = json.load(open(cfg_path))
    base = os.path.dirname(os.path.abspath(cfg_path))
    P = lambda p: p if os.path.isabs(p) else os.path.normpath(os.path.join(base, p))
    return cfg, P


def frame_image(P, cfg, f):
    pat = P(cfg['footage']['pattern'])
    im = cv2.imread(pat.format(f=f))
    return im[:, :, ::-1]


def draw(cfg, P, doc, objs, f, size):
    W, H = size
    f0 = cfg['frames'][0]
    i = f - f0
    cm = doc['camera']
    Wc, Hc = cm['W'], cm['H']
    K = np.asarray(cm['K'], float)
    sx, sy = W / Wc, H / Hc
    K2 = K.copy(); K2[0, 0] *= sx; K2[1, 1] *= sy
    K2[0, 2] = (K2[0, 2] + 0.5) * sx - 0.5; K2[1, 2] = (K2[1, 2] + 0.5) * sy - 0.5
    R_wc = np.asarray(cm['R_wc'], float); t_wc = np.asarray(cm['t_wc'], float)
    bg = cv2.resize(frame_image(P, cfg, f), (W, H), interpolation=cv2.INTER_AREA)
    ov = bg.copy()
    sil = np.zeros((H, W, 3), np.uint8)
    for ob in objs:
        M = np.asarray(doc['objects'][ob.name]['world_rows'][i], float).reshape(4, 4)
        A = M[:3, :3].T
        s = np.cbrt(np.linalg.det(A))
        Rc = R_wc @ (A / s)
        tc = R_wc @ M[3, :3] + t_wc
        from motiontrack.camera import rvec_of
        rv = rvec_of(Rc)
        ob.scale = s
        rm = raymap(ob, K2, rv, tc, W, H)
        fl = feature_lines(rm) > 0
        hit = rm['hit'].astype(np.uint8) * 255
        cs, _ = cv2.findContours(hit, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        inner = fl & (cv2.erode(hit, np.ones((3, 3), np.uint8)) > 0)
        ov[inner] = (255, 230, 40)
        cv2.drawContours(ov, cs, -1, (255, 30, 40), 1)
        shade = np.clip(np.abs(rm['n'][..., 2]) * 200 + 40, 0, 255).astype(np.uint8)
        sil[rm['hit']] = np.stack([shade] * 3, -1)[rm['hit']]
        sil[inner] = (255, 230, 40)
    cv2.putText(ov, str(f), (10, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
    return ov, sil, bg


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('config')
    ap.add_argument('--frames', type=int, nargs='*')
    ap.add_argument('--size', type=int, nargs=2, default=[1280, 720])
    ap.add_argument('--sheet', action='store_true')
    ap.add_argument('--out', default=None)
    a = ap.parse_args()
    cfg, P = load(a.config)
    doc = motion_io.load(P(cfg['out']['motion']))
    V, Fc = load_obj(P(cfg['mesh']['obj']))
    pid = np.load(P(cfg['mesh']['part_ids']))
    objs = [MeshObject(oc['name'], V, Fc[(pid[Fc] == oc['part']).all(1)]) for oc in cfg['objects']]
    out = a.out or os.path.join(P(cfg['out']['review_dir']), 'check')
    os.makedirs(out, exist_ok=True)
    frames = a.frames or CHECK
    tiles = []
    for f in frames:
        ov, sil, bg = draw(cfg, P, doc, objs, f, tuple(a.size))
        cv2.imwrite(os.path.join(out, f'c{f:04d}.png'), np.concatenate([ov, sil], 1)[:, :, ::-1])
        tiles.append(ov)
    if a.sheet:
        w = 4
        th, tw = tiles[0].shape[:2]
        rows = []
        for r in range(0, len(tiles), w):
            row = tiles[r:r + w] + [np.zeros_like(tiles[0])] * (w - len(tiles[r:r + w]))
            rows.append(np.concatenate(row, 1))
        sheet = np.concatenate(rows, 0)
        cv2.imwrite(os.path.join(out, 'sheet.jpg'), sheet[:, :, ::-1], [cv2.IMWRITE_JPEG_QUALITY, 90])
    print('wrote', out)


if __name__ == '__main__':
    main()
