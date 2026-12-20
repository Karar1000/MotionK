"""Inspect multi-start candidates at chosen frames (true anchor)."""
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
sc = Scene(objs, cam.K, gray=gray); sc.gate, sc.sig_sil = 25, 2.0
ob.R[a], ob.t[a] = Rg[a], tg[a]
Xk, ik = sc.lift_at(ob, a)
E = lambda R, t, f=None: (lambda f:  '%.2fdeg %.1fmm' % (np.degrees(np.linalg.norm(rvec_of(R @ Rg[f].T))), 1000 * np.linalg.norm(ob.centroid(R, t) - ob.centroid(Rg[f], tg[f]))))(CUR[0])
rng = np.random.default_rng(0); CUR = [0]
for fr in (180, 179, 178, 177):
    f = frames.index(fr); CUR[0] = f
    vis = np.isfinite(ob.T[ik, f, 0]) & (ob.Cf[ik, f] > .3)
    mk = lambda sg: Term('pt', Xk[vis], None, None, ob.T[ik[vis], f], None, ob.Cf[ik[vis], f], sg, None)
    # start: GT perturbed by 0.6 deg / 6 mm (typical sequential start)
    R0 = rodrigues(rng.normal(size=3) * np.radians(0.35)) @ Rg[f]; t0 = tg[f] + rng.normal(size=3) * 0.004
    o = sc.eval_term(ob, f, mk(8.0), R0, t0, need=('pose',))
    ev, V = np.linalg.eigh(o['H'])
    print(fr, 'eig ratio weak/strong %.1e' % (ev[0] / ev[-1]), 'start', E(R0, t0))
    starts = [(R0, t0)]
    for v in (V[:, 0], V[:, 1]):
        nr = np.linalg.norm(v[:3])
        for d in (2.0, 4.0):
            for sgn in (1, -1):
                Rn, tn = sc._apply(ob, R0[None], t0[None], sgn * v * np.radians(d) / nr); starts.append((Rn[0], tn[0]))
    for R_, t_ in starts:
        R, t = R_, t_
        for sg in (8, 4):
            R, t = sc.single_frame_fit(ob, f, [mk(sg)], R, t)
        ob.R[f], ob.t[f] = R, t; sc.update_sil(ob, [f])
        R2, t2 = sc.single_frame_fit(ob, f, [mk(2.0), ob.sil[f]], R, t)
        ct = sc.eval_term(ob, f, mk(2.0), R2, t2)['cost']; cs = sc.eval_term(ob, f, ob.sil[f], R2, t2)['cost']
        print('   start', E(R_, t_), '| coarse', E(R, t), 'c8 %.0f' % sc.eval_term(ob, f, mk(8.0), R, t)['cost'], '| final', E(R2, t2), 'trk %.0f sil %.0f' % (ct, cs))
    ob.R[f], ob.t[f] = Rg[f], tg[f]; sc.update_sil(ob, [f])
    print('   GT: c8 %.0f trk %.0f sil %.0f' % (sc.eval_term(ob, f, mk(8.0), Rg[f], tg[f])['cost'], sc.eval_term(ob, f, mk(2.0), Rg[f], tg[f])['cost'], sc.eval_term(ob, f, ob.sil[f], Rg[f], tg[f])['cost']))
