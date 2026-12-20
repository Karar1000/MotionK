"""Sequential init from the true anchor (gt) or from the outline fit (fit); per-frame error vs ground truth."""
import sys, time, numpy as np
sys.path.insert(0, 'dev')
from harness import build
from motiontrack.camera import rodrigues, rvec_of
from motiontrack.solve.scene import Scene
name, mode = sys.argv[2], sys.argv[3]
cfg, cam, objs, anchors, gray, frames = build(sys.argv[1], objs_sel=[name])
ob = objs[0]; a = anchors[0]
gt = np.load(f'cache/synth/gt_{name}.npy')
Rg = np.zeros((len(gt), 3, 3)); tg = np.zeros((len(gt), 3))
for i in range(len(gt)):
    r, t, s = cam.pose_from_world_rows(i, gt[i]); Rg[i] = rodrigues(r); tg[i] = t
sc = Scene(objs, cam.K, gray=gray, log=print)
if mode == 'gt':
    ob.R[a], ob.t[a] = Rg[a], tg[a]
else:
    for o, (gate, ss) in enumerate(((60, 4.0), (40, 2.0), (25, 2.0))):
        sc.gate, sc.sig_sil = gate, ss; sc.update_sil(ob); sc.pose_lm(ob, 4)
orig = sc.multistart_fit
def w(ob_, g, pts, R, t, prior, gnc):
    R2, t2 = orig(ob_, g, pts, R, t, prior, gnc)
    print(frames[g], 'start %.2fdeg' % np.degrees(np.linalg.norm(rvec_of(R @ Rg[g].T))), '-> %.2fdeg %.1fmm' % (np.degrees(np.linalg.norm(rvec_of(R2 @ Rg[g].T))), 1000 * np.linalg.norm(ob.centroid(R2, t2) - ob.centroid(Rg[g], tg[g]))), flush=True)
    return R2, t2
sc.multistart_fit = w
t0 = time.time(); sc.gate, sc.sig_sil = 25, 2.0
sc.sequential(ob, a)
er = [np.degrees(np.linalg.norm(rvec_of(ob.R[f] @ Rg[f].T))) for f in range(len(frames))]
ep = [1000 * np.linalg.norm(ob.centroid(ob.R[f], ob.t[f]) - ob.centroid(Rg[f], tg[f])) for f in range(len(frames))]
print('time %.0fs' % (time.time() - t0))
for f in range(0, len(frames), 6): print(frames[f], 'err %.2fdeg %.1fmm' % (er[f], ep[f]))
print('median %.2fdeg %.1fmm  max %.2fdeg %.1fmm' % (np.median(er), np.median(ep), max(er), max(ep)))
