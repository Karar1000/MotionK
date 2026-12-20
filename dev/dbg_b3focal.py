"""For several focal multipliers: refit outline at anchor+look frames, lift at anchor, track-fit ahead."""
import sys, numpy as np
sys.path.insert(0, 'dev')
from harness import build
from motiontrack.solve.scene import Scene, Term
name = sys.argv[1]; a_frame = int(sys.argv[2])
cfg, cam, sobjs, anchors, gray, frames = build('configs/beat3.json', objs_sel=[name])
sc = Scene(sobjs, cam.K, gray=gray, log=lambda *a: None)
ob = sobjs[0]
o = np.load(f'dev/_b3_outline_{name}.npz')
a = frames.index(a_frame); sgn = -1 if a > ob.F // 2 else 1
look = [a + sgn * k for k in (1, 3, 6, 10)]
sc.gate, sc.sig_sil = 25, 1.5
for m in [float(x) for x in sys.argv[3].split(',')]:
    sc.m = m
    ob.R, ob.t = o['R'].copy(), o['t'].copy()
    for f in range(ob.F):
        cz = ob.centroid(ob.R[f], ob.t[f])[2]
        ob.t[f] = ob.t[f] + np.array([0, 0, (m - 1) * cz])
    best = None
    # anchor: outline fit, multi-start over spin/tilt via the weakest directions
    R, t = ob.R[a], ob.t[a]
    for _ in range(3):
        sc.update_sil(ob, [a]); R, t = sc.single_frame_fit(ob, a, [ob.sil[a]], R, t); ob.R[a], ob.t[a] = R, t
    Xk, ik = sc.lift_at(ob, a, 0.3, 3000)
    Rg, tg = R, t; errs = []
    for g in look:
        vis = np.isfinite(ob.T[ik, g, 0]) & (ob.Cf[ik, g] > 0.3)
        li, lw = ob.lw(Xk[vis])
        for sg in (8.0, 3.0, 1.5):
            T = Term('pt', Xk[vis], li, lw, ob.T[ik[vis], g], None, ob.Cf[ik[vis], g], sg, None)
            Rg, tg = sc.single_frame_fit(ob, g, [T], Rg, tg)
        Xc = ob.s * Xk[vis] @ Rg.T + tg; K = sc.Km(g)
        uv = Xc[:, :2] / Xc[:, 2:3] * [K[0, 0], K[1, 1]] + K[:2, 2]
        errs.append(np.median(np.linalg.norm(uv - ob.T[ik[vis], g], axis=1)))
    print(f'{name} focal x{m:.2f} (fx {5333 * m:.0f}px, depth {ob.t[a][2]:.2f}): track err ahead {[frames[g] for g in look]} = {np.round(errs, 2)}', flush=True)
