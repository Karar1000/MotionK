import sys, time, numpy as np
sys.path.insert(0, 'dev')
from harness import build
from motiontrack.camera import rodrigues, rvec_of
from motiontrack.solve.scene import Scene
name = sys.argv[2]
cfg, cam, objs, anchors, gray, frames = build(sys.argv[1], objs_sel=[name])
ob = objs[0]; a = anchors[0]
gt = np.load(f'cache/synth/gt_{name}.npy')
Rg = np.zeros((len(gt), 3, 3)); tg = np.zeros((len(gt), 3))
for i in range(len(gt)):
    r, t, s = cam.pose_from_world_rows(i, gt[i]); Rg[i] = rodrigues(r); tg[i] = t
def err():
    er = np.array([np.degrees(np.linalg.norm(rvec_of(ob.R[f] @ Rg[f].T))) for f in range(ob.F)])
    ep = np.array([1000 * np.linalg.norm(ob.centroid(ob.R[f], ob.t[f]) - ob.centroid(Rg[f], tg[f])) for f in range(ob.F)])
    return 'GT err med %.2fdeg max %.2f | %.1fmm max %.1f' % (np.median(er), er.max(), np.median(ep), ep.max())
sc = Scene(objs, cam.K, gray=gray, log=print)
T0 = time.time()
for o, (gate, ss) in enumerate(((60, 4.0), (40, 2.0), (25, 2.0))):
    sc.gate, sc.sig_sil = gate, ss; sc.update_sil(ob); sc.pose_lm(ob, 4)
print('outline', err(), '%.0fs' % (time.time() - T0))
sc.gate, sc.sig_sil = 25, 2.0
sc.sequential(ob, a); print('sequential', err(), '%.0fs' % (time.time() - T0))
np.savez(f'dev/_seq_{name}.npz', R=ob.R, t=ob.t)
sc.register_offset(ob); print('registered', err(), '%.0fs' % (time.time() - T0))
np.savez(f'dev/_solved_{name}.npz', R=ob.R, t=ob.t)
