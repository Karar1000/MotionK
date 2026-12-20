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
E = lambda R, t, f: '%.2fdeg %.1fmm' % (np.degrees(np.linalg.norm(rvec_of(R @ Rg[f].T))), 1000 * np.linalg.norm(ob.centroid(R, t) - ob.centroid(Rg[f], tg[f])))
orig = sc.multistart_fit
def w(ob_, g, pts, R, t, prior, gnc):
    if frames[g] in (181, 180, 179):
        T8 = Term('pt', pts[0], pts[1], pts[2], pts[3], None, pts[4], 8.0, None)
        print('   orthonormality |RR^T-I| start %.2e  prev %.2e  anchor %.2e' % (np.abs(R @ R.T - np.eye(3)).max(), np.abs(ob.R[g + 1] @ ob.R[g + 1].T - np.eye(3)).max(), np.abs(ob.R[a] @ ob.R[a].T - np.eye(3)).max()))
        print(frames[g], 'n pts', len(pts[0]), 'start', E(R, t, g), 'Xk finite', np.isfinite(pts[0]).all(), 'obs finite', np.isfinite(pts[3]).all(), 'w', pts[4].min())
        for lab, pr in (('prior', prior), ('noprior', None)):
            R2, t2 = sc.single_frame_fit(ob_, g, [T8], R, t, prior=pr)
            print('   single', lab, E(R2, t2, g), 'c8 %.0f GT %.0f' % (sc.eval_term(ob, g, T8, R2, t2)['cost'], sc.eval_term(ob, g, T8, Rg[g], tg[g])['cost']))
        e8 = sc.eval_term(ob, g, T8, Rg[g], tg[g])['e']
        for it in (8, 30, 100, 400):
            R3, t3 = sc.single_frame_fit(ob_, g, [T8], R, t, iters=it)
            print('   iters', it, E(R3, t3, g), 'c8 %.1f' % sc.eval_term(ob, g, T8, R3, t3)['cost'])
        R3, t3 = sc.single_frame_fit(ob_, g, [T8], Rg[g], tg[g], iters=50)
        print('   from GT ->', E(R3, t3, g), 'c8 %.1f' % sc.eval_term(ob, g, T8, R3, t3)['cost'])
        o = sc.eval_term(ob, g, T8, R, t, need=('pose',)); ev, V = np.linalg.eigh(o['H'])
        dd = np.r_[rvec_of(Rg[g] @ R.T), ob.centroid(Rg[g], tg[g]) - ob.centroid(R, t)]
        print('   start->GT direction in eigenbasis (rot deg / pos mm scaled):', np.round(V.T @ dd * 1000, 2), 'eigs', np.array2string(ev, precision=1))
        for thr in ():
            k = e8 < thr
            Tk = Term('pt', pts[0][k], None, None, pts[3][k], None, pts[4][k], 8.0, None)
            R3, t3 = sc.single_frame_fit(ob_, g, [Tk], R, t)
            print('   inliers <%dpx (%d):' % (thr, k.sum()), E(R3, t3, g))
        Xa, ia = sc.lift_at(ob, a)
        vv = np.isfinite(ob.T[ia, g, 0]) & (ob.Cf[ia, g] > .3)
        Ta = Term('pt', Xa[vv], None, None, ob.T[ia[vv], g], None, ob.Cf[ia[vv], g], 8.0, None)
        R3, t3 = sc.single_frame_fit(ob_, g, [Ta], R, t)
        print('   other subset (%d):' % vv.sum(), E(R3, t3, g))
        # residual at GT: largest
        e = sc.eval_term(ob, g, T8, Rg[g], tg[g])['e']
        print('   GT residuals: med %.2f p99 %.1f max %.1f, n>20px %d' % (np.median(e), np.percentile(e, 99), e.max(), (e > 20).sum()))
    R2, t2 = orig(ob_, g, pts, R, t, prior, gnc)
    if frames[g] in (181, 180, 179): print('   multistart ->', E(R2, t2, g))
    if frames[g] == 179: raise SystemExit
    return R2, t2
sc.multistart_fit = w
def dms(g, starts, coarse):
    print('   starts:', ' '.join(E(R_, t_, g) for R_, t_ in starts))
    print('   minima:', ' | '.join('%s c %.1f' % (E(R_, t_, g), c) for c, R_, t_ in coarse))
sc.debug_ms = dms
sc.sequential(ob, a)
