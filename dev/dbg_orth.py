import sys, numpy as np
sys.path.insert(0, 'dev')
from harness import build
from motiontrack.camera import rodrigues, rvec_of
from motiontrack.solve.scene import Scene, Term
cfg, cam, objs, anchors, gray, frames = build(sys.argv[1], objs_sel=['pose_l'])
ob = objs[0]; a = anchors[0]
print('init orth max', max(np.abs(R @ R.T - np.eye(3)).max() for R in ob.R))
sc = Scene(objs, cam.K, gray=gray)
orth = lambda R: np.abs(R @ R.T - np.eye(3)).max()
o1 = sc.single_frame_fit; o2 = sc.multistart_fit; o3 = sc._apply
def w1(ob_, f, terms, R, t, **kw):
    R2, t2 = o1(ob_, f, terms, R, t, **kw)
    if orth(R2) > 1e-9 and orth(R) < 1e-9: print('single_frame_fit broke it at', frames[f], orth(R), '->', orth(R2)); raise SystemExit
    return R2, t2
def w2(ob_, g, pts, R, t, prior, gnc):
    print(frames[g], 'start orth %.1e' % orth(R), 'prev', orth(ob_.R[g + 1])); 
    return o2(ob_, g, pts, R, t, prior, gnc)
sc.single_frame_fit = w1; sc.multistart_fit = w2
def w3(ob_, R, t, dx):
    Rn, tn = o3(ob_, R, t, dx)
    for k in range(len(R)):
        if orth(R[k]) < 1e-9 and orth(Rn[k]) > 1e-9:
            print('_apply broke it', orth(R[k]), orth(Rn[k]), 'dx', dx[6*k:6*k+3], 'rod', orth(rodrigues(dx[6*k:6*k+3]))); raise SystemExit
    return Rn, tn
sc._apply = w3
sc.sequential(ob, a)
