"""Video front end for camera tracking (P21): long point tracks from frames, CPU only.

This follows match-move practice (libmv / Blender's tracker, SynthEyes auto-track):
- **Corners.** Shi-Tomasi corners refined to sub-pixel, spread over the image by a grid quota, and
  topped up wherever tracks have died.
- **Pyramidal Lucas-Kanade, frame to frame,** with a forward-backward check: track back and require
  the round trip to land within `fb_px`.
- **Drift control by keyframe patches.** Each track's position is refined against its patch in an
  anchor frame (the libmv "keyframe" pattern), not only the previous frame. Frame-to-frame errors
  then stop adding up along the track. The anchor moves forward every `anchor_every` frames, or when
  the anchor patch no longer matches (perspective has changed it too much).

Learned trackers (CoWTracker, AllTracker in motiontrack.providers) give drift-free tracks through big
appearance changes. They need the GPU and plug into the same solve, since it only wants (N, F, 2) tracks.
"""
import glob
import os

import cv2
import numpy as np


def load_gray(pattern_or_list):
    files = sorted(glob.glob(pattern_or_list)) if isinstance(pattern_or_list, str) else list(pattern_or_list)
    return [cv2.imread(f, cv2.IMREAD_GRAYSCALE) for f in files], files


def _detect(img, active, max_new, min_dist, quality, grid=(8, 6), mask=None):
    """New corners away from active tracks, with at most an even share per grid cell."""
    H, W = img.shape
    m = np.full((H, W), 255, np.uint8) if mask is None else mask.astype(np.uint8) * 255
    for x, y in active:
        cv2.circle(m, (int(round(x)), int(round(y))), int(min_dist), 0, -1)
    gx, gy = grid
    per = max(1, int(np.ceil(max_new / (gx * gy))))
    out = []
    for j in range(gy):
        for i in range(gx):
            x0, x1 = i * W // gx, (i + 1) * W // gx
            y0, y1 = j * H // gy, (j + 1) * H // gy
            sub = m[y0:y1, x0:x1]
            if not sub.any():
                continue
            c = cv2.goodFeaturesToTrack(img[y0:y1, x0:x1], per, quality, min_dist, mask=sub, blockSize=7)
            if c is not None:
                out.append(c.reshape(-1, 2) + [x0, y0])
    if not out:
        return np.zeros((0, 2), np.float32)
    p = np.vstack(out).astype(np.float32)
    cv2.cornerSubPix(img, p.reshape(-1, 1, 2), (5, 5), (-1, -1),
                     (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_COUNT, 30, 0.01))
    return p[:max_new]


def _with_contrast(frames, tracks, least, size=15):
    H, W = frames[0].shape
    seen = [[] for _ in tracks]
    for f, im in enumerate(frames):
        g = np.asarray(im, np.float32)
        m = cv2.blur(g, (size, size))
        sd = np.sqrt(np.maximum(cv2.blur(g * g, (size, size)) - m * m, 0))
        for t, s in zip(tracks, seen):
            if 0 <= f - t['start'] < len(t['pts']):
                x, y = np.ravel(t['pts'][f - t['start']])
                s.append(sd[min(H - 1, max(0, int(round(float(y))))), min(W - 1, max(0, int(round(float(x)))))])
    return [t for t, s in zip(tracks, seen) if np.median(s) >= least]


def klt_tracks(frames, max_tracks=2000, min_dist=12, quality=0.01, win=21, levels=4, fb_px=0.5,
               anchor_every=10, anchor_px=1.0, min_len=5, reseed_every=1, mask=None, min_contrast=2.5,
               log=print):
    """frames: list of uint8 grey images. Returns tracks (N, F, 2) float64 (nan = not tracked).
    min_contrast: tracks whose surroundings vary less than this (median grey-level std) are dropped: on an
    empty backdrop the tracker follows noise, not the scene.
    mask: optional (H, W) bool, where corners may start (False = ignore, e.g. a moving object)."""
    F = len(frames)
    H, W = frames[0].shape
    lk = dict(winSize=(win, win), maxLevel=levels,
              criteria=(cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_COUNT, 40, 0.01))
    lk_ref = dict(winSize=(win, win), maxLevel=1, flags=cv2.OPTFLOW_USE_INITIAL_FLOW,
                  criteria=(cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_COUNT, 40, 0.003))
    tracks = []                                   # list of dict(start, pts list)
    act = []                                      # indices of active tracks
    anchor = {}                                   # track -> (frame index, position there)
    p0 = _detect(frames[0], [], max_tracks, min_dist, quality, mask=mask)
    for p in p0:
        tracks.append(dict(start=0, pts=[p.astype(np.float64)]))
        act.append(len(tracks) - 1)
        anchor[len(tracks) - 1] = (0, p.astype(np.float32))
    n_refined = n_reanchored = 0
    for f in range(1, F):
        prev, cur = frames[f - 1], frames[f]
        if act:
            P = np.array([tracks[i]['pts'][-1] for i in act], np.float32).reshape(-1, 1, 2)
            Q, st, _ = cv2.calcOpticalFlowPyrLK(prev, cur, P, None, **lk)
            Pb, stb, _ = cv2.calcOpticalFlowPyrLK(cur, prev, Q, None, **lk)
            fb = np.linalg.norm((Pb - P).reshape(-1, 2), axis=1)
            q = Q.reshape(-1, 2)
            ok = (st.ravel() == 1) & (stb.ravel() == 1) & (fb < fb_px) & \
                 (q[:, 0] >= 2) & (q[:, 0] <= W - 3) & (q[:, 1] >= 2) & (q[:, 1] <= H - 3)
            # drift control: refine against the anchor-frame patch, seeded by the frame-to-frame estimate
            by_anchor = {}
            for k, i in enumerate(act):
                if ok[k]:
                    by_anchor.setdefault(anchor[i][0], []).append(k)
            for af, ks in by_anchor.items():
                if af == f - 1:
                    continue
                A = np.array([anchor[act[k]][1] for k in ks], np.float32).reshape(-1, 1, 2)
                guess = q[ks].reshape(-1, 1, 2).copy()
                R, sr, _ = cv2.calcOpticalFlowPyrLK(frames[af], cur, A, guess, **lk_ref)
                Rb, srb, _ = cv2.calcOpticalFlowPyrLK(cur, frames[af], R, A.copy(), **lk_ref)
                r = R.reshape(-1, 2)
                good = (sr.ravel() == 1) & (srb.ravel() == 1) & \
                       (np.linalg.norm((Rb - A).reshape(-1, 2), axis=1) < fb_px) & \
                       (np.linalg.norm(r - q[ks], axis=1) < anchor_px)
                for j, k in enumerate(ks):
                    if good[j]:
                        q[k] = r[j]
                        n_refined += 1
                    else:                      # the anchor patch no longer matches: re-anchor here
                        anchor[act[k]] = (f, q[k].astype(np.float32))
                        n_reanchored += 1
            still = []
            for k, i in enumerate(act):
                if ok[k]:
                    tracks[i]['pts'].append(q[k].astype(np.float64))
                    still.append(i)
                    if f - anchor[i][0] >= anchor_every:
                        anchor[i] = (f, q[k].astype(np.float32))
            act = still
        if f % reseed_every == 0 and len(act) < max_tracks:
            cur_pts = [tracks[i]['pts'][-1] for i in act]
            new = _detect(cur, cur_pts, max_tracks - len(act), min_dist, quality, mask=mask)
            for p in new:
                tracks.append(dict(start=f, pts=[p.astype(np.float64)]))
                act.append(len(tracks) - 1)
                anchor[len(tracks) - 1] = (f, p.astype(np.float32))
    keep = [t for t in tracks if len(t['pts']) >= min_len]
    if min_contrast > 0:
        keep = _with_contrast(frames, keep, min_contrast)
    out = np.full((len(keep), F, 2), np.nan)
    for n, t in enumerate(keep):
        out[n, t['start']:t['start'] + len(t['pts'])] = np.array(t['pts'])
    lens = np.array([len(t['pts']) for t in keep])
    if log:
        log(f'klt: {len(keep)} tracks of >= {min_len} frames (median {int(np.median(lens)) if len(lens) else 0}), '
            f'{n_refined} keyframe refinements, {n_reanchored} re-anchors')
    return out
