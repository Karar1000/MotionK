"""Full Scene.solve on the synthetic shot with per-stage ground-truth errors."""
import sys, time, json, numpy as np
sys.path.insert(0, 'dev')
from harness import build
from motiontrack.camera import rodrigues, rvec_of
from motiontrack.solve.scene import Scene
sel = sys.argv[2].split(',')
kw = json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}
cfg, cam, objs, anchors, gray, frames = build(sys.argv[1], objs_sel=sel)
GT = {}
for ob in objs:
    gt = np.load(f'cache/synth/gt_{ob.name}.npy')
    Rg = np.zeros((len(gt), 3, 3)); tg = np.zeros((len(gt), 3))
    for i in range(len(gt)):
        r, t, s = cam.pose_from_world_rows(i, gt[i]); Rg[i] = rodrigues(r); tg[i] = t
    GT[ob.name] = (Rg, tg)
T0 = time.time()
def state(label):
    out = []
    for ob in objs:
        Rg, tg = GT[ob.name]
        er = np.array([np.degrees(np.linalg.norm(rvec_of(ob.R[f] @ Rg[f].T))) for f in range(ob.F)])
        ep = np.array([1000 * np.linalg.norm(ob.centroid(ob.R[f], ob.t[f]) - ob.centroid(Rg[f], tg[f])) for f in range(ob.F)])
        out.append(f'{ob.name} GT err med {np.median(er):.2f}deg max {er.max():.2f} | {np.median(ep):.1f}mm max {ep.max():.1f}')
    return '\n        ' + ' ; '.join(out) + f'  [{time.time() - T0:.0f}s]'
sc = Scene(objs, cam.K, gray=gray, log=lambda *a: print(*a, flush=True))
sc.on_state = state
sc.solve(anchors, **kw)
for ob in objs:
    Rg, tg = GT[ob.name]
    V = ob.V0 - ob.c; ev, E = np.linalg.eigh(V.T @ V); long_ax = E[:, -1]; mid_ax = E[:, -2]; short_ax = E[:, 0]
    axes = np.array([rvec_of(Rg[f].T @ ob.R[f]) for f in range(ob.F)])
    m = axes.mean(0)
    print(ob.name, 'object-frame error rvec mean (deg)', np.round(np.degrees(m), 2), '| along long %.2f mid %.2f short %.2f deg' % tuple(np.degrees([m @ long_ax, m @ mid_ax, m @ short_ax])),
          '| extents (m)', np.round(np.sqrt(ev / len(V)) * 2 * ob.s, 3))
    np.savez(f'dev/_solved_{ob.name}.npz', R=ob.R, t=ob.t)

