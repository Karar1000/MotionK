import sys, numpy as np, cv2
sys.path.insert(0, 'dev')
from harness import build
from motiontrack.camera import rodrigues, rvec_of
name = sys.argv[1]; fa, fb = int(sys.argv[2]), int(sys.argv[3]); cfgp = sys.argv[4] if len(sys.argv) > 4 else 'configs/beat3.json'
cfg, cam, sobjs, anchors, gray, frames = build(cfgp, objs_sel=[name])
ob = sobjs[0]; a, b = frames.index(fa), frames.index(fb)
if 'beat3' in cfgp:
    o = np.load(f'dev/_b3_outline_{name}.npz'); R, t = o['R'], o['t']
else:
    gt = np.load(f'cache/synth/gt_{name}.npy'); R = np.zeros((ob.F, 3, 3)); t = np.zeros((ob.F, 3))
    for i in range(ob.F):
        r, tt, s = cam.pose_from_world_rows(i, gt[i]); R[i] = rodrigues(r); t[i] = tt
ok = (ob.Cf[:, a] > 0.3) & (ob.Cf[:, b] > 0.3) & np.isfinite(ob.T[:, a, 0]) & np.isfinite(ob.T[:, b, 0])
A, B = ob.T[ok, a].astype(np.float32), ob.T[ok, b].astype(np.float32)
H, inl = cv2.findHomography(A, B, cv2.RANSAC, 1.0)
K = cam.K[a]
n_sol, Rs, ts, ns = cv2.decomposeHomographyMat(H, K)
# model face normal at frame a (camera frame): the largest planar face = short axis direction
ev, E = np.linalg.eigh(np.cov((ob.V0 - ob.c).T)); short = E[:, 0]
nm = R[a] @ short
nm = nm if nm[2] < 0 else -nm     # facing the camera
# model relative rotation a->b
Rab = R[b] @ R[a].T
print(f'{name} {fa}->{fb}: {len(A)} tracks, inliers {inl.mean():.2f}')
print('  model face normal (cam) at a:', np.round(nm, 3), '| model rel rotation', np.round(np.degrees(rvec_of(Rab)), 2), 'deg')
for k in range(n_sol):
    n = ns[k].ravel(); n = n if n[2] < 0 else -n
    ang = np.degrees(np.arccos(np.clip(abs(n @ nm), -1, 1)))
    print(f'  sol {k}: plane normal {np.round(n, 3)} (angle to model face {ang:.1f} deg) rel rotation {np.round(np.degrees(rvec_of(Rs[k])), 2)} deg')
