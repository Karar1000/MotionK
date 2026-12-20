import sys, numpy as np
sys.path.insert(0, 'dev')
from harness import build
from motiontrack.camera import rodrigues, rvec_of
from motiontrack.solve.scene import Scene, Term
name = sys.argv[2]
cfg, cam, objs, anchors, gray, frames = build(sys.argv[1], objs_sel=[name])
ob = objs[0]; a = anchors[0]
gt = np.load(f'cache/synth/gt_{name}.npy')
Rg = np.zeros((len(gt), 3, 3)); tg = np.zeros((len(gt), 3))
for i in range(len(gt)):
    r, t, s = cam.pose_from_world_rows(i, gt[i]); Rg[i] = rodrigues(r); tg[i] = t
sc = Scene(objs, cam.K, gray=gray)
ob.R[a], ob.t[a] = Rg[a], tg[a]
def nos(ob_, frames_=None):
    for f in (frames_ or []): ob_.sil[f] = None
sc.update_sil = nos
def e(R, t, f):
    return np.degrees(np.linalg.norm(rvec_of(R @ Rg[f].T))), 1000 * np.linalg.norm(ob.centroid(R, t) - ob.centroid(Rg[f], tg[f]))
orig = sc.single_frame_fit
def w(ob_, f, terms, R, t, **kw):
    R2, t2 = orig(ob_, f, terms, R, t, **kw)
    if frames[f] == 178 and terms[0].sigma == 8.0:
        for label, kw2 in (('noprior', dict()), ('prior50', dict(kw, iters=50)), ('noprior50', dict(iters=50))):
            R3, t3 = orig(ob_, f, terms, R, t, **kw2)
            print('   test', label, '%.2fdeg %.1fmm' % e(R3, t3, f), 'cost %.0f' % sc.eval_term(ob, f, terms[0], R3, t3)['cost'])
        Rp, pp, wr, wt = kw['prior']
        print('   prior centre err %.2fdeg %.1fmm' % e(Rp, pp - ob.s * Rp @ ob.c, f), 'weights', wr, wt)
        raise SystemExit
    if 174 <= frames[f] <= 183 and terms:
        T = terms[0]
        cg = sc.eval_term(ob, f, T, Rg[f], tg[f])['cost']; c0 = sc.eval_term(ob, f, T, R, t)['cost']; c1 = sc.eval_term(ob, f, T, R2, t2)['cost']
        Rp, pp, wr, wt = kw['prior']
        pr = lambda R_, t_: wr * np.sum(rvec_of(R_ @ Rp.T) ** 2) + wt * np.sum((ob.centroid(R_, t_) - pp) ** 2)
        print(frames[f], 'sigma', T.sigma, 'start %.2fdeg %.1fmm' % e(R, t, f), '-> %.2fdeg %.1fmm' % e(R2, t2, f),
              '| data cost start %.0f fit %.0f GT %.0f | prior fit %.0f GT %.0f' % (c0, c1, cg, pr(R2, t2), pr(Rg[f], tg[f])), flush=True)
    return R2, t2
sc.single_frame_fit = w
sc.sequential(ob, a)
