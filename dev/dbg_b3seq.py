import sys, time, numpy as np
sys.path.insert(0, 'dev')
from harness import build
from motiontrack.solve.scene import Scene
name = sys.argv[1]
cfg, cam, sobjs, anchors, gray, frames = build('configs/beat3.json', objs_sel=[name])
sc = Scene(sobjs, cam.K, gray=gray, log=print)
ob = sobjs[0]
X, ob.X = ob.X, None
for o in range(3):
    sc.gate = (60, 40, 25)[o]; sc.sig_sil = 4.0 if o == 0 else 2.0
    sc.update_sil(ob); sc.pose_lm(ob, 4)
s0 = [x.get('sil_med') for x in sc.stats(ob)]
R0, t0 = ob.R.copy(), ob.t.copy()
np.savez(f'dev/_b3_outline_{name}.npz', R=R0, t=t0)
sc.gate, sc.sig_sil = 25, 2.0
seen = {}
orig = sc.multistart_fit
def wrapped(ob_, g, pts, R, t, prior, gnc=(8.0, 4.0, 2.0)):
    out = orig(ob_, g, pts, R, t, prior, gnc)
    seen[g] = 0 if pts is None else len(pts[0])
    return out
sc.multistart_fit = wrapped
t1 = time.time(); sc.sequential(ob, anchors[0]); print('seq', round(time.time() - t1), 's')
s1 = [x.get('sil_med') for x in sc.stats(ob)]
np.savez(f'dev/_b3_seq_{name}.npz', R=ob.R, t=ob.t)
from motiontrack.camera import rvec_of
for i in range(0, ob.F, 3):
    dr = np.degrees(np.linalg.norm(rvec_of(ob.R[i] @ R0[i].T)))
    print(frames[i], f'outline-fit sil {s0[i]}  seq sil {s1[i]}  key pts {seen.get(i)}  rot change {dr:.2f}deg')
