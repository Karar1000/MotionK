"""AllTracker (Harley et al. 2025) adapter: dense flow from a query frame to every other frame,
on a crop around the object, sampled at the shared query points."""
import os
import sys
import numpy as np
import cv2

from .query import query_points, sample_field

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(_HERE, '..', '..', 'third_party'))
_model = None


def _alltracker():
    global _model
    if _model is None:
        import torch
        d = os.path.join(ROOT, 'alltracker-master')
        if d not in sys.path:
            sys.path.insert(0, d)
        import nets.blocks as _blocks
        # the backbone's ImageNet init downloads torchvision weights that the checkpoint overwrites anyway
        _init = _blocks.ConvNeXt.__init__
        if not getattr(_init, '_no_download', False):
            def _init_nodl(self, *a, **k):
                k['init_weights'] = False
                _init(self, *a, **k)
            _init_nodl._no_download = True
            _blocks.ConvNeXt.__init__ = _init_nodl
        from nets.alltracker import Net
        m = Net(16)
        sd = torch.load(os.path.join(ROOT, 'weights', 'alltracker.pth'), map_location='cpu')
        m.load_state_dict(sd['model'], strict=True)
        m.cuda().eval()
        for p in m.parameters():
            p.requires_grad = False
        _model = m
    return _model


def dense(clip, iters=4):
    """clip (T,h,w,3) uint8 -> traj (T,h,w,2) absolute positions of frame-0 pixels, visconf (T,h,w)."""
    import torch
    model = _alltracker()
    T, h, w, _ = clip.shape
    x = torch.from_numpy(np.ascontiguousarray(clip)).permute(0, 3, 1, 2).float()[None]
    grid = torch.stack(torch.meshgrid(torch.arange(w), torch.arange(h), indexing='xy'), 0).float()
    with torch.no_grad(), torch.autocast('cuda', dtype=torch.bfloat16):
        fl, vc, _, _ = model.forward_sliding(x.cuda(), iters=iters, sw=None, is_training=False)
    traj = (fl[0].float().cpu() + grid).permute(0, 2, 3, 1).numpy()
    v = vc[0].float().cpu().numpy()
    torch.cuda.empty_cache()
    return traj, v[:, 0] * v[:, 1]


def tracks(rgb, masks, query_frames, max_side=896, grid_step=8, erode_px=4, visconf_thr=0.3,
           points=None, margin=24, log=print):
    F_, H, W = masks.shape
    ys, xs = np.where(masks.max(0) > 0)
    x0, x1 = max(0, xs.min() - margin), min(W, xs.max() + 1 + margin)
    y0, y1 = max(0, ys.min() - margin), min(H, ys.max() + 1 + margin)
    cw, ch = x1 - x0, y1 - y0
    s = min(1.0, max_side / max(cw, ch))
    w, h = max(8, int(cw * s) // 8 * 8), max(8, int(ch * s) // 8 * 8)
    sx, sy = w / cw, h / ch
    clip = np.stack([cv2.resize(rgb[i, y0:y1, x0:x1], (w, h), interpolation=cv2.INTER_AREA) for i in range(F_)])
    log(f'  alltracker crop {cw}x{ch} -> {w}x{h}')
    out_t, out_c, out_q = [], [], []
    for q in query_frames:
        pts = points[q] if points is not None else query_points(masks[q], grid_step, erode_px)
        cxy = np.c_[(pts[:, 0] - x0 + 0.5) * sx - 0.5, (pts[:, 1] - y0 + 0.5) * sy - 0.5]
        n = len(pts)
        T = np.full((n, F_, 2), np.nan, np.float32)
        Cf = np.zeros((n, F_), np.float32)
        T[:, q] = pts; Cf[:, q] = 1.0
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
            log(f'  alltracker q={q} dir={direction:+d} frames={len(idx)}')
        T[Cf < visconf_thr] = np.nan
        out_t.append(T); out_c.append(Cf); out_q.append(np.full(n, q))
    return np.concatenate(out_t), np.concatenate(out_c), np.concatenate(out_q)
