"""Foreground masks and their contours.

colour_key_mask: foreground = saturated pixels over a grey/neutral backdrop (product shots).
Other keys (difference to a clean plate, chroma, a learned matte) can be added with the same
signature: rgb (H,W,3) uint8 -> mask uint8 {0,255}.
"""
import numpy as np
import cv2


def colour_key_mask(rgb, sat_thresh=26, open_px=5, close_px=5, min_area=2000):
    im = rgb.astype(np.int16)
    sat = (im.max(2) - im.min(2))
    m = (sat > sat_thresh).astype(np.uint8) * 255
    if open_px:
        m = cv2.morphologyEx(m, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (open_px, open_px)))
    if close_px:
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (close_px, close_px)))
    n, lab, stats, _ = cv2.connectedComponentsWithStats(m, 8)
    keep = np.zeros(n, bool)
    keep[1:] = stats[1:, cv2.CC_STAT_AREA] >= min_area
    return (keep[lab] * 255).astype(np.uint8)


def backdrop_key_mask(rgb, coarse=10.0, deg=3, open_px=5, min_area=3000, fill_holes=True, return_alpha=False):
    """Foreground over a smooth backdrop (studio sweep / gradient), with a sub-pixel-correct edge.

    1. coarse mask: colour distance to a smooth backdrop model > `coarse` (catches near-white or
       desaturated highlights a saturation key misses).
    2. backdrop model: per-channel 2D polynomial of degree `deg`, fitted to pixels far from the coarse
       mask (refitted once).
    3. edge: a boundary pixel is a mix p = a*f + (1-a)*b of the nearby foreground colour f and the
       backdrop b, so a = (p-b).(f-b)/|f-b|^2; the mask keeps a >= 0.5. This puts the outline where
       the pixel is half wood, independent of how bright or saturated the wood is."""
    H, W = rgb.shape[:2]
    im = rgb.astype(np.float32)
    ys, xs = np.mgrid[0:H:8, 0:W:8]
    xn, yn = xs.ravel() / W * 2 - 1, ys.ravel() / H * 2 - 1

    def basis(x, y):
        return np.stack([x ** i * y ** j for i in range(deg + 1) for j in range(deg + 1 - i)], 1)

    def fit_bg(m_far):
        keep = m_far[ys.ravel(), xs.ravel()]
        A = basis(xn[keep], yn[keep])
        sub = im[ys.ravel()[keep], xs.ravel()[keep]]
        coef, *_ = np.linalg.lstsq(A, sub, rcond=None)
        gy, gx = np.mgrid[0:H, 0:W]
        Bf = basis((gx.ravel() / W * 2 - 1).astype(np.float32), (gy.ravel() / H * 2 - 1).astype(np.float32))
        return (Bf @ coef).reshape(H, W, 3).astype(np.float32)

    # initial guess: neutral pixels are backdrop
    sat = im.max(2) - im.min(2)
    m_far = sat < 6
    bg = fit_bg(m_far)
    for _ in range(2):
        D = np.linalg.norm(im - bg, axis=2)
        m0 = (D > coarse).astype(np.uint8) * 255
        if open_px:
            m0 = cv2.morphologyEx(m0, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (open_px, open_px)))
        n, lab, stats, _ = cv2.connectedComponentsWithStats(m0, 8)
        keep = np.zeros(n, bool); keep[1:] = stats[1:, cv2.CC_STAT_AREA] >= min_area
        m0 = (keep[lab] * 255).astype(np.uint8)
        m_far = cv2.dilate(m0, np.ones((31, 31), np.uint8)) == 0
        bg = fit_bg(m_far)
    D = np.linalg.norm(im - bg, axis=2)
    # alpha at the edge band
    inner = cv2.erode(m0, np.ones((5, 5), np.uint8)) > 0
    wsum = cv2.boxFilter(inner.astype(np.float32), -1, (11, 11), normalize=False)
    fsum = cv2.boxFilter(im * inner[..., None], -1, (11, 11), normalize=False)
    f = fsum / np.maximum(wsum, 1e-6)[..., None]
    fb = f - bg
    a = ((im - bg) * fb).sum(2) / np.maximum((fb * fb).sum(2), 1e-6)
    band = (cv2.dilate(m0, np.ones((7, 7), np.uint8)) > 0) & ~inner & (wsum > 0)
    m = m0 > 0
    m[band] = a[band] >= 0.5
    m = m.astype(np.uint8) * 255
    n, lab, stats, _ = cv2.connectedComponentsWithStats(m, 8)
    keep = np.zeros(n, bool); keep[1:] = stats[1:, cv2.CC_STAT_AREA] >= min_area
    m = (keep[lab] * 255).astype(np.uint8)
    if fill_holes:
        cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        m = np.zeros_like(m)
        cv2.drawContours(m, cs, -1, 255, -1)
    if return_alpha:
        return m, np.clip(a, 0, 1), bg
    return m


def split_by_prediction(mask, predicted):
    """Assign connected components of `mask` to objects by overlap with predicted masks.
    predicted: list of uint8 masks. Returns list of uint8 masks (one per object)."""
    n, lab = cv2.connectedComponents(mask, connectivity=8)
    out = [np.zeros_like(mask) for _ in predicted]
    if n <= 1:
        return out
    # overlap counts, with a dilated prediction so near-misses still assign
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (31, 31))
    scores = np.zeros((n, len(predicted)))
    for j, p in enumerate(predicted):
        pd = cv2.dilate(p, k) > 0
        scores[:, j] = np.bincount(lab[pd], minlength=n)[:n]
    for c in range(1, n):
        if scores[c].max() > 0:
            out[int(scores[c].argmax())][lab == c] = 255
    return out


def contour_samples(mask, step=3, border=4, smooth=5, edge_offset=0.5):
    """Outer contour points of a mask with outward unit normals, sampled every `step` px.
    Points within `border` px of the image edge are dropped (the edge is the frame, not the object).
    A traced contour runs through the centres of the boundary pixels, half a pixel inside the real
    edge; `edge_offset` moves each point out along its normal (measured: +0.50 px vs exact outlines)."""
    H, W = mask.shape
    cs, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    P, Nn = [], []
    for c in cs:
        c = c[:, 0, :].astype(np.float64)
        if len(c) < 20:
            continue
        # smooth along the contour (circular)
        k = np.ones(smooth) / smooth
        cx = np.convolve(np.r_[c[-smooth:, 0], c[:, 0], c[:smooth, 0]], k, 'same')[smooth:-smooth]
        cy = np.convolve(np.r_[c[-smooth:, 1], c[:, 1], c[:smooth, 1]], k, 'same')[smooth:-smooth]
        cc = np.c_[cx, cy]
        tng = np.roll(cc, -2, 0) - np.roll(cc, 2, 0)
        nrm = np.c_[tng[:, 1], -tng[:, 0]]
        nrm /= np.linalg.norm(nrm, axis=1, keepdims=True) + 1e-9
        # make normals point outward: test a step along the normal
        probe = np.round(cc + 2.5 * nrm).astype(int)
        probe[:, 0] = probe[:, 0].clip(0, W - 1); probe[:, 1] = probe[:, 1].clip(0, H - 1)
        inside = mask[probe[:, 1], probe[:, 0]] > 0
        nrm[inside] *= -1
        cc = cc + edge_offset * nrm
        sel = np.arange(0, len(cc), step)
        cc, nrm = cc[sel], nrm[sel]
        ok = (cc[:, 0] > border) & (cc[:, 0] < W - 1 - border) & (cc[:, 1] > border) & (cc[:, 1] < H - 1 - border)
        P.append(cc[ok]); Nn.append(nrm[ok])
    if not P:
        return np.zeros((0, 2)), np.zeros((0, 2))
    return np.concatenate(P), np.concatenate(Nn)


def iou(a, b):
    a = a > 0; b = b > 0
    u = (a | b).sum()
    return float((a & b).sum() / u) if u else 1.0


def clean_outline(mask, target=1.12, radii=(3, 5, 8, 12)):
    """Remove dust/particle fringe stuck to a solid part's outline: open with the smallest disc that makes the outline
    as smooth as a rigid part's (perimeter / hull perimeter <= target). On ARC beat 3 this needs r3-r8 and removes
    < 1.2% of the area, but takes out the 1-2 px outward bias that otherwise reads as the part lurching toward camera."""
    m = (np.asarray(mask) > 0).astype(np.uint8)
    def rag(x):
        cs, _ = cv2.findContours(x, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        if not cs:
            return 9.0
        c = max(cs, key=cv2.contourArea)
        return cv2.arcLength(c, True) / max(cv2.arcLength(cv2.convexHull(c), True), 1e-6)
    if rag(m) <= target:
        return m * 255
    best = m
    for r in radii:
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))
        best = cv2.morphologyEx(m, cv2.MORPH_OPEN, k)
        n, lab, st, _ = cv2.connectedComponentsWithStats(best)
        if n > 1:   # keep the part, drop detached dust specks
            best = (lab == 1 + np.argmax(st[1:, cv2.CC_STAT_AREA])).astype(np.uint8)
        if rag(best) <= target:
            break
    return best * 255
