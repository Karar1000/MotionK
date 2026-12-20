"""Layer extraction and per-property measurement from a Capture Bundle v1 (P7)."""
import json
import math
import os
import re
from pathlib import Path

import cv2
import numpy as np

_MATRIX_RE = re.compile(r'matrix(?:3d)?\(([^)]+)\)')
_BLUR_RE = re.compile(r'blur\(([\d.]+)px\)')


def parse_css_transform(transform_str):
    """Parse CSS computed `transform` (matrix / matrix3d / none) into (tx, ty, sx, sy, rot_deg)."""
    if not transform_str or transform_str == 'none':
        return 0.0, 0.0, 1.0, 1.0, 0.0
    m = _MATRIX_RE.search(transform_str)
    if not m:
        return 0.0, 0.0, 1.0, 1.0, 0.0
    vals = [float(x.strip()) for x in m.group(1).split(',')]
    if len(vals) == 6:
        a, b, c, d, tx, ty = vals
    elif len(vals) == 16:
        # Column-major 4x4: [m11,m12,m13,m14, m21,m22,m23,m24, ..., m41,m42,m43,m44]
        a, b, c, d, tx, ty = vals[0], vals[1], vals[4], vals[5], vals[12], vals[13]
    else:
        return 0.0, 0.0, 1.0, 1.0, 0.0
    sx = math.hypot(a, b)
    sy = math.hypot(c, d)
    if a * d - b * c < 0:
        sy = -sy
    rot_deg = math.degrees(math.atan2(b, a))
    return float(tx), float(ty), float(sx), float(sy), float(rot_deg)


def parse_blur_px(filter_str):
    if not filter_str or filter_str == 'none':
        return 0.0
    m = _BLUR_RE.search(filter_str)
    return float(m.group(1)) if m else 0.0


def load_bundle_meta(bundle_dir):
    bundle_dir = os.path.abspath(bundle_dir)
    manifest = json.loads(Path(os.path.join(bundle_dir, 'manifest.json')).read_text(encoding='utf-8'))
    fps = float(manifest['clock']['fps'])
    n_frames = int(manifest['clock']['frame_count'])
    ft = manifest['clock'].get('frame_times_ms', 'uniform')
    if ft == 'uniform':
        times_ms = np.arange(n_frames, dtype=np.float64) * (1000.0 / fps)
    else:
        times_ms = np.asarray(ft, dtype=np.float64)
    return manifest, times_ms


def measure_layers(bundle_dir, sample_colors=True):
    """Extract per-layer time series from hints.jsonl and frames/*.png.

    Returns:
        dict with keys:
          - 'manifest': manifest dict
          - 'times_ms': (F,) float64 array of frame timestamps in ms
          - 'layers': dict[layer_id -> {
                'id', 'tag', 'present': (F,) bool,
                'props': {
                    'x', 'y', 'width', 'height',
                    'tx', 'ty', 'scaleX', 'scaleY', 'rotation',
                    'opacity', 'blur'
                } -> (F,) float64 arrays (NaN where absent),
                'rgb': (F, 3) float64 median RGB sampled from rendered frames (if sample_colors)
            }]
    """
    bundle_dir = os.path.abspath(bundle_dir)
    manifest, times_ms = load_bundle_meta(bundle_dir)
    n_frames = len(times_ms)
    hints_path = os.path.join(bundle_dir, 'hints.jsonl')
    if not os.path.isfile(hints_path):
        raise FileNotFoundError(f'hints.jsonl not found in {bundle_dir}')

    rows = []
    with open(hints_path, 'r', encoding='utf-8') as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))

    dpr = float(manifest['viewport'].get('device_pixel_ratio', 1.0))
    prop_names = ('x', 'y', 'width', 'height', 'tx', 'ty', 'scaleX', 'scaleY', 'rotation', 'opacity', 'blur')
    layers = {}

    def _ensure_layer(el):
        eid = el['id']
        if eid not in layers:
            layers[eid] = {
                'id': eid,
                'tag': el.get('tag', 'div'),
                'present': np.zeros(n_frames, dtype=bool),
                'props': {k: np.full(n_frames, np.nan, dtype=np.float64) for k in prop_names},
                'rgb': np.full((n_frames, 3), np.nan, dtype=np.float64),
            }
        return layers[eid]

    frames_dir = os.path.join(bundle_dir, 'frames')
    for row in rows:
        fi = int(row['frame'])
        if fi < 0 or fi >= n_frames:
            continue
        img_rgb = None
        if sample_colors:
            fpath = os.path.join(frames_dir, f'{fi:06d}.png')
            if os.path.isfile(fpath):
                bgr = cv2.imread(fpath, cv2.IMREAD_COLOR)
                if bgr is not None:
                    img_rgb = bgr[:, :, ::-1]
        H_img, W_img = (img_rgb.shape[:2] if img_rgb is not None else (0, 0))

        for el in row.get('elements', ()):
            lay = _ensure_layer(el)
            lay['present'][fi] = True
            rx, ry, rw, rh = [float(v) for v in el['rect']]
            tx, ty, sx, sy, rot = parse_css_transform(el.get('transform', 'none'))
            op = float(el.get('opacity', 1.0))
            bl = parse_blur_px(el.get('filter', 'none'))
            vals = (rx, ry, rw, rh, tx, ty, sx, sy, rot, op, bl)
            for k, v in zip(prop_names, vals):
                lay['props'][k][fi] = v

            if img_rgb is not None and rw >= 2 and rh >= 2:
                # Sample interior center patch to avoid antialiased border pixels
                cx = int(round((rx + 0.5 * rw) * dpr))
                cy = int(round((ry + 0.5 * rh) * dpr))
                px0 = max(0, cx - 2)
                px1 = min(W_img, cx + 3)
                py0 = max(0, cy - 2)
                py1 = min(H_img, cy + 3)
                if px1 > px0 and py1 > py0:
                    lay['rgb'][fi] = np.median(img_rgb[py0:py1, px0:px1].reshape(-1, 3), axis=0)

    return {'manifest': manifest, 'times_ms': times_ms, 'layers': layers}
