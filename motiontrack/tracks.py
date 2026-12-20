"""Long 2D feature tracks: pyramidal Lucas-Kanade with forward-backward checking.

Returns an array tracks[k, i] = (u, v) for track k at frame index i, NaN where not tracked.
Model-free: used by the 3D rigid solver and the 2D (screen/UI) solver alike.
"""
import numpy as np
import cv2


def klt_tracks(grays, masks, max_pts=800, min_dist=8, quality=0.002, win=21, levels=4,
               fb_thresh=0.6, erode_px=7, block=7, clahe=True, verbose=False):
    F = len(grays)
    if clahe:
        cl = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
        grays = [cl.apply(g) for g in grays]
    lk = dict(winSize=(win, win), maxLevel=levels,
              criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 40, 0.01))
    ker = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * erode_px + 1, 2 * erode_px + 1))
    inner = [cv2.erode(m, ker) for m in masks]
    tracks = []          # list of (start, [pts])
    act_id = np.zeros(0, int)
    act_pt = np.zeros((0, 2), np.float32)
    for i in range(F):
        if i > 0 and len(act_id):
            p0 = act_pt.reshape(-1, 1, 2)
            p1, st, _ = cv2.calcOpticalFlowPyrLK(grays[i - 1], grays[i], p0, None, **lk)
            p0b, st2, _ = cv2.calcOpticalFlowPyrLK(grays[i], grays[i - 1], p1, None, **lk)
            p1 = p1.reshape(-1, 2); p0b = p0b.reshape(-1, 2)
            fb = np.linalg.norm(p0b - act_pt, axis=1)
            H, W = grays[i].shape
            ok = (st.ravel() == 1) & (st2.ravel() == 1) & (fb < fb_thresh)
            pi = np.round(p1).astype(int)
            inb = (pi[:, 0] >= 0) & (pi[:, 0] < W) & (pi[:, 1] >= 0) & (pi[:, 1] < H)
            ok &= inb
            ok[ok] &= inner[i][pi[ok, 1], pi[ok, 0]] > 0
            for k, p in zip(act_id[ok], p1[ok]):
                tracks[k][1].append(p)
            act_id, act_pt = act_id[ok], p1[ok].astype(np.float32)
        # top up with new corners away from existing ones
        need = max_pts - len(act_id)
        if need > 20:
            m = inner[i].copy()
            for p in act_pt:
                cv2.circle(m, (int(p[0]), int(p[1])), min_dist, 0, -1)
            new = cv2.goodFeaturesToTrack(grays[i], need, quality, min_dist, mask=m, blockSize=block)
            if new is not None:
                new = new.reshape(-1, 2)
                new = cv2.cornerSubPix(grays[i], new.astype(np.float32), (5, 5), (-1, -1),
                                       (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 20, 0.03))
                ids = np.arange(len(tracks), len(tracks) + len(new))
                for p in new:
                    tracks.append((i, [p]))
                act_id = np.r_[act_id, ids]
                act_pt = np.r_[act_pt, new].astype(np.float32)
        if verbose and i % 10 == 0:
            print(f'  klt frame {i}: active {len(act_id)} total {len(tracks)}', flush=True)
    out = np.full((len(tracks), F, 2), np.nan, np.float32)
    for k, (s, pts) in enumerate(tracks):
        out[k, s:s + len(pts)] = np.asarray(pts)
    return out


def drop_short(tr, min_len=3):
    n = (~np.isnan(tr[:, :, 0])).sum(1)
    return tr[n >= min_len]
