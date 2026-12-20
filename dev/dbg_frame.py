import sys, numpy as np
sys.path.insert(0, 'dev')
from harness import build
from motiontrack.camera import rodrigues, rvec_of
from motiontrack.solve.scene import Scene, Term
name = sys.argv[2]; f_lo, f_hi = int(sys.argv[3]), int(sys.argv[4])
cfg, cam, objs, anchors, gray, frames = build(sys.argv[1], objs_sel=[name])
ob = objs[0]; a = anchors[0]
gt = np.load(f'cache/synth/gt_{name}.npy')
Rg = np.zeros((len(gt), 3, 3)); tg = np.zeros((len(gt), 3))
for i in range(len(gt)):
    r, t, s = cam.pose_from_world_rows(i, gt[i]); Rg[i] = rodrigues(r); tg[i] = t
sc = Scene(objs, cam.K, gray=gray)
# fit each frame in [f_lo, f_hi] INDEPENDENTLY from the GT pose (perturbed), tracks lifted at the anchor with GT
ob.R[a], ob.t[a] = Rg[a], tg[a]
Xk, ik = sc.lift_at(ob, a)
rng = np.random.default_rng(0)
for f in range(frames.index(f_hi), frames.index(f_lo) - 1, -1):
    vis = np.isfinite(ob.T[ik, f, 0]) & (ob.Cf[ik, f] > .3)
    T = Term('pt', Xk[vis], None, None, ob.T[ik[vis], f], None, ob.Cf[ik[vis], f], 2.0, None)
    eg = sc.eval_term(ob, f, T, Rg[f], tg[f])['e']
    out = []
    for trial in range(3):
        R0 = rodrigues(rng.normal(size=3) * np.radians(0.3)) @ Rg[f]
        t0 = tg[f] + rng.normal(size=3) * 0.003
        R, t = R0, t0
        for sg in (8, 4, 2):
            T.sigma = sg
            R, t = sc.single_frame_fit(ob, f, [T], R, t, iters=20)
        dr = np.degrees(np.linalg.norm(rvec_of(R @ Rg[f].T))); dp = 1000 * np.linalg.norm(ob.centroid(R, t) - ob.centroid(Rg[f], tg[f]))
        T.sigma = 2.0
        ef = sc.eval_term(ob, f, T, R, t)
        out.append('%.2fdeg %.1fmm cost %.0f' % (dr, dp, ef['cost']))
    T.sigma = 2.0
    print(frames[f], 'n', vis.sum(), 'GT err med %.2f p90 %.2f cost %.0f |' % (np.median(eg), np.percentile(eg, 90), sc.eval_term(ob, f, T, Rg[f], tg[f])['cost']), ' ; '.join(out), flush=True)
