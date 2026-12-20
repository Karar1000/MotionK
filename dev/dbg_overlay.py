import sys, numpy as np, cv2
sys.path.insert(0, 'dev')
from harness import build
from motiontrack.camera import rodrigues, rvec_of
name = sys.argv[2]; frs = [int(x) for x in sys.argv[3].split(',')]
cfg, cam, objs, anchors, gray, frames = build(sys.argv[1], objs_sel=[name])
ob = objs[0]; W, H = cfg['work_size']
gt = np.load(f'cache/synth/gt_{name}.npy'); d = np.load(f'dev/_solved_{name}.npz')
tiles = []
for fr in frs:
    f = frames.index(fr)
    r, t, s = cam.pose_from_world_rows(f, gt[f])
    mg = ob.mesh.mask(cam.K[f], r, t, W, H)
    me = ob.mesh.mask(cam.K[f], rvec_of(d['R'][f]), d['t'][f], W, H)
    img = cv2.cvtColor(gray[f], cv2.COLOR_GRAY2BGR)
    for m, col in ((mg, (0, 255, 0)), (me, (0, 0, 255))):
        cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        cv2.drawContours(img, cs, -1, col, 1)
    Rg = rodrigues(r); de = ob.centroid(d['R'][f], d['t'][f]) - ob.centroid(Rg, t)
    V = ob.V0 - ob.c; ev, E = np.linalg.eigh(V.T @ V)
    do = Rg.T @ de / s
    cv2.putText(img, f'{fr} pos err obj-frame long {1000*s*do@E[:,-1]:.1f} wide {1000*s*do@E[:,-2]:.1f} thick {1000*s*do@E[:,0]:.1f} mm', (30, 60), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (255, 255, 255), 3)
    if len(sys.argv) > 4:
        x0, y0, x1, y1 = [int(v) for v in sys.argv[4].split(',')]
        img = cv2.resize(img[y0:y1, x0:x1], ((x1 - x0) * 960 // (x1 - x0), (y1 - y0) * 960 // (x1 - x0)), interpolation=cv2.INTER_NEAREST)
        tiles.append(img)
    else:
        tiles.append(cv2.resize(img, (960, 540)))
cv2.imwrite('dev/_overlay.jpg', np.concatenate(tiles, 0))
