"""Learned long-range point trackers as track providers (same output as tracks.klt_tracks).

AllTracker (Harley et al. 2025): dense flow from a query frame to every other frame.
We run it on a crop around each object (all-pairs correlation memory grows with resolution^2),
from several query frames, and sample a grid of points inside the object's mask on each
query frame. Output: tracks (N, F, 2) in working-resolution pixels, NaN where invisible or
low confidence, plus conf (N, F).

Other providers (CoWTracker, CoTracker3) plug in with the same signature.
"""
import os
import sys
import numpy as np
import cv2

_HERE = os.path.dirname(os.path.abspath(__file__))
ALLTRACKER_DIR = os.path.normpath(os.path.join(_HERE, '..', 'third_party', 'alltracker-master'))
ALLTRACKER_URL = "https://huggingface.co/aharley/alltracker/resolve/main/alltracker.pth"

_model = None


def _alltracker():
    global _model
    if _model is None:
        import torch
        if ALLTRACKER_DIR not in sys.path:
            sys.path.insert(0, ALLTRACKER_DIR)
        from nets.alltracker import Net
        m = Net(16)
        sd = torch.hub.load_state_dict_from_url(ALLTRACKER_URL, map_location='cpu')
        m.load_state_dict(sd['model'], strict=True)
        m.cuda().eval()
        for p in m.parameters():
            p.requires_grad = False
        _model = m
    return _model


def _crop_box(masks, margin, W, H):
    ys, xs = np.nonzero(np.max(masks, 0))
    x0, x1 = max(xs.min() - margin, 0), min(xs.max() + margin + 1, W)
    y0, y1 = max(ys.min() - margin, 0), min(ys.max() + margin + 1, H)
    return int(x0), int(y0), int(x1), int(y1)


def alltracker_dense(rgb_crop, q, iters=4):
    """rgb_crop: (F,h,w,3) uint8 (h,w divisible by 8). Returns traj (F,2,h,w), visconf (F,2,h,w)."""
    import torch
    model = _alltracker()
    F, h, w, _ = rgb_crop.shape
    x = torch.from_numpy(rgb_crop).permute(0, 3, 1, 2).float()[None]  # 1,F,3,h,w
    grid = torch.stack(torch.meshgrid(torch.arange(w), torch.arange(h), indexing='xy'), 0).float()  # 2,h,w
    with torch.no_grad(), torch.autocast('cuda', dtype=torch.bfloat16):
        parts_f, parts_v = [], []
        fl, vc, _, _ = model.forward_sliding(x[:, q:].cuda(), iters=iters, sw=None, is_training=False)
        fwd_t, fwd_v = fl[0].float() + grid, vc[0].float()
        if q > 0:
            fl, vc, _, _ = model.forward_sliding(x[:, :q + 1].flip([1]).cuda(), iters=iters, sw=None, is_training=False)
            bwd_t = (fl[0].float() + grid).flip([0])[:-1]
            bwd_v = vc[0].float().flip([0])[:-1]
            traj = torch.cat([bwd_t, fwd_t], 0)
            visc = torch.cat([bwd_v, fwd_v], 0)
        else:
            traj, visc = fwd_t, fwd_v
        torch.cuda.empty_cache()
    return traj.numpy(), visc.numpy()


def alltracker_tracks(rgb, masks, query_frames, grid_step=6, max_dim=1024, margin=48,
                      erode_px=6, conf_thr=0.5, mask_dilate=12, log=print):
    """rgb: (F,H,W,3) working-res frames; masks: (F,H,W) uint8 of ONE object.
    query_frames: frame indices to seed from. Returns tracks (N,F,2), conf (N,F), seed (N,)."""
    F, H, W, _ = rgb.shape
    x0, y0, x1, y1 = _crop_box(masks, margin, W, H)
    cw, ch = x1 - x0, y1 - y0
    s = min(1.0, max_dim / max(cw, ch))
    w8, h8 = int(cw * s) // 8 * 8, int(ch * s) // 8 * 8
    sx, sy = w8 / cw, h8 / ch
    crop = np.stack([cv2.resize(im[y0:y1, x0:x1], (w8, h8), interpolation=cv2.INTER_AREA) for im in rgb])
    log(f'    alltracker crop {cw}x{ch} at ({x0},{y0}) -> {w8}x{h8}')
    ker = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * erode_px + 1, 2 * erode_px + 1))
    kd = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * mask_dilate + 1, 2 * mask_dilate + 1))
    loose = np.stack([cv2.dilate(m, kd) for m in masks])
    all_tr, all_cf, all_seed = [], [], []
    for q in query_frames:
        traj, visc = alltracker_dense(crop, q)
        inner = cv2.erode(masks[q], ker)
        gy, gx = np.mgrid[0:H:grid_step, 0:W:grid_step]
        sel = inner[gy, gx] > 0
        gx, gy = gx[sel], gy[sel]
        # sample in crop coords (nearest pixel of the crop grid)
        cx = np.clip(np.round((gx - x0 + 0.5) * sx - 0.5).astype(int), 0, w8 - 1)
        cy = np.clip(np.round((gy - y0 + 0.5) * sy - 0.5).astype(int), 0, h8 - 1)
        tr = traj[:, :, cy, cx].transpose(2, 0, 1)          # N,F,2 crop px
        vc = visc[:, :, cy, cx].transpose(2, 0, 1)          # N,F,2 (vis, conf)
        u = (tr[..., 0] + 0.5) / sx - 0.5 + x0
        v = (tr[..., 1] + 0.5) / sy - 0.5 + y0
        conf = vc[..., 0] * vc[..., 1]
        ok = conf > conf_thr
        ui = np.clip(np.round(u).astype(int), 0, W - 1); vi = np.clip(np.round(v).astype(int), 0, H - 1)
        fidx = np.broadcast_to(np.arange(F), u.shape)
        ok &= loose[fidx, vi, ui] > 0
        ok &= (u >= 0) & (u < W) & (v >= 0) & (v < H)
        out = np.stack([u, v], -1).astype(np.float32)
        out[~ok] = np.nan
        all_tr.append(out); all_cf.append(np.where(ok, conf, 0).astype(np.float32))
        all_seed.append(np.full(len(out), q))
        log(f'    query f-index {q}: {len(out)} pts, mean visible frames {ok.sum(1).mean():.1f}')
    return np.concatenate(all_tr), np.concatenate(all_cf), np.concatenate(all_seed)
