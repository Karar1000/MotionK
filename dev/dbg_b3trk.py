import sys, numpy as np, cv2, os
sys.path.insert(0, 'dev')
name = sys.argv[1]; fa, fb = int(sys.argv[2]), int(sys.argv[3])
rgb = np.load('cache/b3/frames_1430942073.npy', mmap_mode='r')
d = np.load(f'cache/b3/tracks_consensus_{name}.npz'); T, C, q = d['tracks'], d['conf'], d['seed']
ia, ib = fa - 138, fb - 138
ok = (C[:, ia] > 0.3) & (C[:, ib] > 0.3) & np.isfinite(T[:, ia, 0]) & np.isfinite(T[:, ib, 0])
idx = np.where(ok)[0]
rng = np.random.default_rng(1); idx = rng.choice(idx, min(40, len(idx)), replace=False)
A, B = np.array(rgb[ia]).copy(), np.array(rgb[ib]).copy()
cols = [tuple(int(c) for c in cv2.cvtColor(np.uint8([[[h, 255, 255]]]), cv2.COLOR_HSV2RGB)[0, 0]) for h in np.linspace(0, 179, len(idx))]
for k, c in zip(idx, cols):
    cv2.circle(A, tuple(np.round(T[k, ia]).astype(int)), 6, c, 2)
    cv2.circle(B, tuple(np.round(T[k, ib]).astype(int)), 6, c, 2)
pts = T[idx, ia]
x0, y0 = np.clip(pts.min(0).astype(int) - 60, 0, None); x1, y1 = pts.max(0).astype(int) + 60
x0 = max(0, min(x0, 1920 - 10)); y0 = max(0, min(y0, 1080 - 10))
pb = T[idx, ib]
x0 = min(x0, int(pb[:, 0].min()) - 60); y0 = min(y0, int(pb[:, 1].min()) - 60)
x1 = max(x1, int(pb[:, 0].max()) + 60); y1 = max(y1, int(pb[:, 1].max()) + 60)
x0, y0 = max(0, x0), max(0, y0); x1, y1 = min(1920, x1), min(1080, y1)
out = np.concatenate([A[y0:y1, x0:x1], B[y0:y1, x0:x1]], 1)
h = 900; out = cv2.resize(out, (int(out.shape[1] * h / out.shape[0]), h))
cv2.putText(out, f'{fa}', (10, 40), 0, 1.2, (255, 255, 255), 3); cv2.putText(out, f'{fb}', (out.shape[1] // 2 + 10, 40), 0, 1.2, (255, 255, 255), 3)
cv2.imwrite(f'dev/_trk_{name}_{fa}_{fb}.jpg', out[:, :, ::-1])
print('crop', x0, y0, x1, y1, 'seeds', np.unique(q[idx]), 'median motion', np.median(np.linalg.norm(T[idx, ib] - T[idx, ia], axis=1)))
