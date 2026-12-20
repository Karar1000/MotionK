"""CoWTracker (CVPR 2026) dense point tracker adapter.

The network tracks every pixel of the FIRST frame of the clip it is given. To track from any query
frame q we run it twice: on frames q..end (forward) and on frames q..start (reversed).
Runs on a crop that covers the object's region over the whole clip, resized to multiples of 112
(ViT patch 14 x ResNet stride 16), in sliding windows that fit a 16 GB GPU.
"""
import os
import sys
import numpy as np
import torch
import cv2

from .query import query_points, sample_field

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.normpath(os.path.join(_HERE, '..', '..', 'third_party'))
_MODEL = None
WINDOW, MEMORY = 12, 8


def _model():
    global _MODEL
    if _MODEL is None:
        p = os.path.join(_ROOT, 'cowtracker-main')
        if p not in sys.path:
            sys.path.insert(0, p)
        from cowtracker.models.cowtracker_windowed import CoWTrackerWindowed
        _MODEL = CoWTrackerWindowed.from_checkpoint(os.path.join(_ROOT, 'weights', 'cowtracker_model.pth'),
                                                    window_len=WINDOW, stride=WINDOW,
                                                    device='cuda', dtype=torch.float16)
        _MODEL.windowed.num_memory_frames = MEMORY
        _MODEL.eval()
    return _MODEL


def dense(video):
    """video (T, h, w, 3) uint8 -> tracks (T, h, w, 2) (x, y) and visconf (T, h, w).
    Query = frame 0 pixel centres."""
    m = _model()
    v = torch.from_numpy(np.ascontiguousarray(video)).permute(0, 3, 1, 2).float().cuda()
    with torch.no_grad(), torch.amp.autocast(device_type='cuda', dtype=torch.float16):
        p = m(video=v)
    tr = p['track'][0].float().cpu().numpy()
    vc = (p['vis'][0].float() * p['conf'][0].float()).cpu().numpy()
    del p, v
    torch.cuda.empty_cache()
    return tr, vc


def crop_box(masks, W, H, margin=24):
    ys, xs = np.where(masks.max(0) > 0)
    x0, x1 = max(0, xs.min() - margin), min(W, xs.max() + 1 + margin)
    y0, y1 = max(0, ys.min() - margin), min(H, ys.max() + 1 + margin)
    return x0, y0, x1, y1


def tracks(rgb, masks, query_frames, max_side=672, grid_step=8, erode_px=4, visconf_thr=0.3,
           points=None, log=print):
    """rgb (F,H,W,3) uint8, masks (F,H,W) uint8 for ONE object, query_frames: frame indices.
    points: optional {q: (n,2) work px}; default = grid inside the eroded mask at q.
    Returns tracks (N,F,2) work px (nan = not visible), conf (N,F), seed (N,)."""
    F_, H, W = masks.shape
    x0, y0, x1, y1 = crop_box(masks, W, H)
    cw, ch = x1 - x0, y1 - y0
    s = min(1.0, max_side / max(cw, ch))
    w = max(112, int(round(cw * s / 112)) * 112)
    h = max(112, int(round(ch * s / 112)) * 112)
    sx, sy = w / cw, h / ch
    clip = np.stack([cv2.resize(rgb[i, y0:y1, x0:x1], (w, h), interpolation=cv2.INTER_AREA) for i in range(F_)])
    log(f'  cowtracker crop {cw}x{ch} -> {w}x{h}')
    out_t, out_c, out_q = [], [], []
    for q in query_frames:
        pts = points[q] if points is not None else query_points(masks[q], grid_step, erode_px)
        cxy = np.c_[(pts[:, 0] - x0 + 0.5) * sx - 0.5, (pts[:, 1] - y0 + 0.5) * sy - 0.5]
        n = len(pts)
        T = np.full((n, F_, 2), np.nan, np.float32)
        Cf = np.zeros((n, F_), np.float32)
        T[:, q] = pts
        Cf[:, q] = 1.0
        for direction in (1, -1):
            idx = list(range(q, F_)) if direction == 1 else list(range(q, -1, -1))
            if len(idx) < 2:
                continue
            tr, vc = dense(clip[idx])
            for k, fi in enumerate(idx[1:], 1):
                p = sample_field(tr[k], cxy)
                c = sample_field(vc[k][..., None], cxy)[:, 0]
                T[:, fi, 0] = (p[:, 0] + 0.5) / sx - 0.5 + x0
                T[:, fi, 1] = (p[:, 1] + 0.5) / sy - 0.5 + y0
                Cf[:, fi] = c
            log(f'  cowtracker q={q} dir={direction:+d} frames={len(idx)}')
        T[Cf < visconf_thr] = np.nan
        out_t.append(T); out_c.append(Cf); out_q.append(np.full(n, q))
    return np.concatenate(out_t), np.concatenate(out_c), np.concatenate(out_q)
