"""Grid over the anchor's spin/tilt: refit outline with rotation held, lift, track-fit a few frames ahead."""
import sys, time, numpy as np
sys.path.insert(0, 'dev')
from harness import build
from motiontrack.solve.scene import Scene, Term, orthonormal
from motiontrack.camera import rodrigues, rvec_of
name = sys.argv[1]; a_frame = int(sys.argv[2]) if len(sys.argv) > 2 else 216
cfg, cam, sobjs, anchors, gray, frames = build('configs/beat3.json', objs_sel=[name])
sc = Scene(sobjs, cam.K, gray=gray, log=lambda *a: None)
ob = sobjs[0]
o = np.load(f'dev/_b3_outline_{name}.npz'); ob.R, ob.t = o['R'].copy(), o['t'].copy()
a = frames.index(a_frame)
sgn = -1 if a > ob.F // 2 else 1
look = [a + sgn * k for k in (1, 3, 6)]
ev, E = np.linalg.eigh(np.cov((ob.V0 - ob.c).T)); L, M, S = E[:, 2], E[:, 1], E[:, 0]
sc.gate, sc.sig_sil = 25, 1.5
R0, t0 = o['R'][a].copy(), o['t'][a].copy()
def evaluate(dR_obj):
    R = orthonormal(R0 @ dR_obj)
    c = ob.centroid(R0, t0); t = c - ob.s * R @ ob.c
    ob.R[a], ob.t[a] = R, t
    for _ in range(2):
        sc.update_sil(ob, [a])
        R, t = sc.single_frame_fit(ob, a, [ob.sil[a]], R, t, prior=(R, ob.centroid(R, t), 1 / np.radians(0.05) ** 2, 0.0))
        ob.R[a], ob.t[a] = R, t
    sc.update_sil(ob, [a]); sil = sc.eval_term(ob, a, ob.sil[a], R, t)
    silres = np.median(np.abs(sil['r'])) if 'r' in sil else np.nan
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
    return silres, errs
print(name, 'anchor', a_frame, 'look', [frames[g] for g in look])
res = []
t1 = time.time()
for sp in np.arange(-12, 12.1, 3):
    for tl in np.arange(-12, 12.1, 3):
        dR = rodrigues(np.radians(sp) * L) @ rodrigues(np.radians(tl) * M)
        s, e = evaluate(dR)
        res.append((sp, tl, s, e)); 
res.sort(key=lambda x: sum(x[3]))
for sp, tl, s, e in res[:8]:
    print(f'spin {sp:+5.1f} tilt {tl:+5.1f}  anchor outline |r| med {s:.2f}  track err ahead {np.round(e, 2)}')
base = [r for r in res if r[0] == 0 and r[1] == 0][0]
print('base (outline-fit):', f'outline {base[2]:.2f}', np.round(base[3], 2), f'{time.time() - t1:.0f}s')
