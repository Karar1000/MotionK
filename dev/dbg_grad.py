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
f = frames.index(179)
vis = np.isfinite(ob.T[ik, f, 0]) & (ob.Cf[ik, f] > .3)
T = Term('pt', Xk[vis], None, None, ob.T[ik[vis], f], None, ob.Cf[ik[vis], f], 8.0, None)
E = lambda R, t: '%.2fdeg %.1fmm' % (np.degrees(np.linalg.norm(rvec_of(R @ Rg[f].T))), 1000 * np.linalg.norm(ob.centroid(R, t) - ob.centroid(Rg[f], tg[f])))
rng = np.random.default_rng(3)
for trial in range(6):
    R0 = rodrigues(rng.normal(size=3) * np.radians(0.3)) @ Rg[f]; t0 = tg[f] + rng.normal(size=3) * 0.004
    R1, t1 = sc.single_frame_fit(ob, f, [T], R0, t0, iters=50)
    o = sc.eval_term(ob, f, T, R1, t1, need=('pose',))
    c0 = o['cost']; gn = np.zeros(6)
    for k in range(6):
        h = 1e-6
        d = np.zeros(6); d[k] = h
        Rp, tp = sc._apply(ob, R1[None], t1[None], d); Rm, tm = sc._apply(ob, R1[None], t1[None], -d)
        gn[k] = (sc.eval_term(ob, f, T, Rp[0], tp[0])['cost'] - sc.eval_term(ob, f, T, Rm[0], tm[0])['cost']) / (2 * h)
    print('start', E(R0, t0), '-> fit', E(R1, t1), 'cost %.2f' % c0, '| numeric grad', np.array2string(gn, precision=1), '| 2*analytic', np.array2string(2 * o['g'], precision=1))
