"""Generic motion file: per object, per frame 4x4 world matrix (row-vector convention) + quality.

{
  "format": "motiontrack/1",
  "fps": 24, "frames": [138, ...],
  "camera": {"W":..,"H":..,"K":[...3x3 per frame or one], "world_to_cam_cv": [...]},
  "objects": {
     "<name>": {"model": "rigid3d", "scale": s,
                "world_rows": [[16 floats] per frame],
                "quality": {"iou": [...], "feat_err_px": [...], ...}}
  }
}
2D models store "matrix2d" (3x3 homography / affine) per frame instead of world_rows.
"""
import json
import numpy as np


def save(path, frames, fps, objects, camera=None, meta=None):
    def conv(o):
        if isinstance(o, np.ndarray):
            return o.tolist()
        if isinstance(o, (np.floating,)):
            return float(o)
        if isinstance(o, (np.integer,)):
            return int(o)
        raise TypeError(type(o))
    doc = dict(format='motiontrack/1', fps=fps, frames=list(map(int, frames)),
               camera=camera or {}, objects=objects, meta=meta or {})
    with open(path, 'w') as fh:
        json.dump(doc, fh, default=conv, indent=1)


def load(path):
    with open(path) as fh:
        return json.load(fh)
