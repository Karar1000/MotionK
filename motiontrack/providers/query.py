"""Shared query points, so different trackers follow exactly the same points (for consensus)."""
import numpy as np
import cv2


def query_points(mask, grid_step=8, erode_px=4):
    """Grid points (work px, float) inside the eroded object mask."""
    m = cv2.erode(mask, np.ones((2 * erode_px + 1,) * 2, np.uint8)) if erode_px else mask
    H, W = m.shape
    gy, gx = np.mgrid[grid_step // 2:H:grid_step, grid_step // 2:W:grid_step]
    sel = m[gy, gx] > 0
    return np.c_[gx[sel], gy[sel]].astype(np.float64)


def sample_field(field, xy):
    """Bilinear sample of a (h,w,C) field at float pixel positions xy (n,2) -> (n,C)."""
    h, w = field.shape[:2]
    x = np.clip(xy[:, 0], 0, w - 1.001); y = np.clip(xy[:, 1], 0, h - 1.001)
    x0 = np.floor(x).astype(int); y0 = np.floor(y).astype(int)
    fx = (x - x0)[:, None]; fy = (y - y0)[:, None]
    f = field.reshape(h, w, -1)
    out = (f[y0, x0] * (1 - fx) * (1 - fy) + f[y0, x0 + 1] * fx * (1 - fy) +
           f[y0 + 1, x0] * (1 - fx) * fy + f[y0 + 1, x0 + 1] * fx * fy)
    return out
