import sys, numpy as np
sys.path.insert(0, 'dev')
from harness import build
from motiontrack.camera import rodrigues, rvec_of
from motiontrack.solve.scene import Scene, Term
cfg, cam, objs, anchors, gray, frames = build(sys.argv[1], objs_sel=['pose_l'])
ob = objs[0]; a = anchors[0]
gt = np.load('cache/synth/gt_pose_l.npy')
Rg = np.zeros((len(gt), 3, 3)); tg = np.zeros((len(gt), 3))
for i in range(len(gt)):
    r, t, s = cam.pose_from_world_rows(i, gt[i]); Rg[i] = rodrigues(r); tg[i] = t
sc = Scene(objs, cam.K, gray=gray)
ob.R[a], ob.t[a] = Rg[a], tg[a]
Xk, ik = sc.lift_at(ob, a)
f = frames.index(178)
vis = np.isfinite(ob.T[ik, f, 0]) & (ob.Cf[ik, f] > .3)
T = Term('pt', Xk[vis], None, None, ob.T[ik[vis], f], None, ob.Cf[ik[vis], f], 8.0, None)
o = sc.eval_term(ob, f, T, Rg[f], tg[f], need=('pose',))
ev, V = np.linalg.eigh(o['H'])
print('eigs at GT', np.array2string(ev, precision=1), '\nweakest vec (rot rad, pos m)', np.round(V[:, 0], 3))
# start 1.1 deg / 11 mm off along the weak direction and along random directions
def e(R, t): return np.degrees(np.linalg.norm(rvec_of(R @ Rg[f].T))), 1000 * np.linalg.norm(ob.centroid(R, t) - ob.centroid(Rg[f], tg[f]))
rng = np.random.default_rng(1)
for name, d in (('weak', V[:, 0] / np.linalg.norm(V[:, 0][:3]) * np.radians(1.1)), ('rand', np.r_[rng.normal(size=3) * 0.011, rng.normal(size=3) * 0.006])):
    R0, t0 = sc._apply(ob, Rg[f][None], tg[f][None], d); R0, t0 = R0[0], t0[0]
    for iters in (8, 50, 300):
        R, t = sc.single_frame_fit(ob, f, [T], R0, t0, iters=iters)
        print(name, 'start %.2fdeg %.1fmm' % e(R0, t0), 'iters', iters, '-> %.3fdeg %.2fmm' % e(R, t), 'cost %.0f (GT %.0f)' % (sc.eval_term(ob, f, T, R, t)['cost'], sc.eval_term(ob, f, T, Rg[f], tg[f])['cost']))
