import sys, numpy as np
sys.path.insert(0, 'dev')
from harness import build
from motiontrack.solve.scene import Scene
from motiontrack.camera import rvec_of
name = sys.argv[1]
cfg, cam, sobjs, anchors, gray, frames = build('configs/beat3.json', objs_sel=[name])
sc = Scene(sobjs, cam.K, gray=gray, log=lambda *a: None)
ob = sobjs[0]
o = np.load(f'dev/_b3_outline_{name}.npz'); s = np.load(f'dev/_b3_seq_{name}.npz')
ob.R, ob.t = o['R'].copy(), o['t'].copy()
a = anchors[0]
Xk, ik = sc.lift_at(ob, a, 0.3, 4000)
print('lifted', len(ik), 'tracks at', frames[a], '| seeds of lifted:', np.unique(ob.q[ik], return_counts=True))
def err(R, t, g):
    vis = np.isfinite(ob.T[ik, g, 0]) & (ob.Cf[ik, g] > 0.3)
    Xc = ob.s * Xk[vis] @ R.T + t
    K = sc.Km(g)
    uv = Xc[:, :2] / Xc[:, 2:3] * [K[0, 0], K[1, 1]] + K[:2, 2]
    e = np.linalg.norm(uv - ob.T[ik[vis], g], axis=1)
    return vis.sum(), np.median(e), np.percentile(e, 90)
for g in (a, a - 1, a - 3, a - 6, a - 10, a - 20):
    n, m1, p1 = err(o['R'][g], o['t'][g], g)
    _, m2, p2 = err(s['R'][g], s['t'][g], g)
    print(frames[g], f'vis {n}  outline-fit pose: track err med {m1:.2f} p90 {p1:.2f}  |  seq pose: med {m2:.2f} p90 {p2:.2f}')
# raw 2D motion of the lifted tracks vs the outline-fit model motion
g = a - 3
d_tr = np.linalg.norm(ob.T[ik, g] - ob.T[ik, a], axis=1)
print('2D track displacement 216->213: median', np.nanmedian(d_tr))
Xc = ob.s * Xk @ o['R'][g].T + o['t'][g]; K = sc.Km(g)
uv_g = Xc[:, :2] / Xc[:, 2:3] * [K[0, 0], K[1, 1]] + K[:2, 2]
Xc = ob.s * Xk @ o['R'][a].T + o['t'][a]; K = sc.Km(a)
uv_a = Xc[:, :2] / Xc[:, 2:3] * [K[0, 0], K[1, 1]] + K[:2, 2]
print('model displacement 216->213 (outline-fit poses): median', np.median(np.linalg.norm(uv_g - uv_a, axis=1)))
print('track pos at anchor vs projected lift:', np.median(np.linalg.norm(uv_a - ob.T[ik, a], axis=1)))
