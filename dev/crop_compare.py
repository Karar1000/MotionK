"""Draw two solves' outlines (real mesh) on the footage and save 3x crops side by side for chosen frames.
usage: python dev/crop_compare.py configs/beat3.json a.npz b.npz out.png 185 190 195"""
import sys, os, json, numpy as np, cv2
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import build

cfgp, pa, pb, outp, fsel = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], [int(x) for x in sys.argv[5:]]
cfg, cam, sobjs, anchors, gray, frames = build(cfgp)
cache = os.path.join(os.path.dirname(os.path.abspath(cfgp)), cfg.get('cache', 'cache'))
rgb = np.load(os.path.join(cache, [f for f in os.listdir(cache) if f.startswith('frames_')][0]))
W, H = cfg['work_size']
ra, rb = [np.load(p, allow_pickle=True)['results'].item() for p in (pa, pb)]
rows = []
for f in fsel:
    i = frames.index(f)
    tiles = []
    for so in sobjs:
        ma = so.mesh.mask(cam.K[i], ra[so.name]['rv'][i], ra[so.name]['tv'][i], W, H)
        mb = so.mesh.mask(cam.K[i], rb[so.name]['rv'][i], rb[so.name]['tv'][i], W, H)
        # crop where the two outlines disagree most (away from the frame border), 160x160 work px, enlarged 3x
        diff = ((ma > 0) ^ (mb > 0)).astype(np.float32)
        edge = cv2.morphologyEx((ma > 0).astype(np.uint8), cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)).astype(np.float32)
        b = 12
        for arr in (diff, edge):
            arr[:b], arr[-b:], arr[:, :b], arr[:, -b:] = 0, 0, 0, 0
        score = cv2.boxFilter(diff if diff.sum() > 50 else edge, -1, (61, 61), normalize=False)
        y1, x1 = np.unravel_index(np.argmax(score), score.shape)
        x0c = int(np.clip(x1 - 80, 0, W - 160)); y0c = int(np.clip(y1 - 80, 0, H - 160))
        img = rgb[i].copy()
        for m, col in ((ma, (0, 255, 255)), (mb, (255, 40, 40))):
            cs, _ = cv2.findContours(m.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
            big = cv2.resize(img[y0c:y0c + 160, x0c:x0c + 160], (480, 480), interpolation=cv2.INTER_NEAREST) if False else None
            cv2.drawContours(img, cs, -1, col, 1, lineType=cv2.LINE_AA)
        crop = cv2.resize(img[y0c:y0c + 160, x0c:x0c + 160], (480, 480), interpolation=cv2.INTER_CUBIC)
        cv2.putText(crop, f'{so.name} f{f}', (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
        tiles.append(crop)
    rows.append(np.concatenate(tiles, 1))
sheet = np.concatenate(rows, 0)
cv2.putText(sheet, 'cyan = mask version (approved)   red = region version', (8, sheet.shape[0] - 10),
            cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
cv2.imwrite(outp, sheet[:, :, ::-1])
print('saved', outp)
