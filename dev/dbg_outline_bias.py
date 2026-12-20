import sys, numpy as np
sys.path.insert(0, 'dev')
from harness import build
from motiontrack.camera import rodrigues, rvec_of
from motiontrack.solve.scene import Scene
for ref in (0.0, 2.0):
    cfg, cam, objs, anchors, gray, frames = build(sys.argv[1])
    sc = Scene(objs, cam.K, gray=gray, refine_outline=ref, log=lambda *a: None)
    sc.gate = 15
    for ob in objs:
        gt = np.load(f'cache/synth/gt_{ob.name}.npy')
        res = []
        for f in range(0, ob.F, 5):
            r, t, s = cam.pose_from_world_rows(f, gt[f]); ob.R[f] = rodrigues(r); ob.t[f] = t
            sc.update_sil(ob, [f]); T = ob.sil[f]
            if T is None: continue
            Xc = ob.s * T.X @ ob.R[f].T + ob.t[f]
            uv = Xc[:, :2] / Xc[:, 2:3] * [cam.K[f, 0, 0], cam.K[f, 1, 1]] + [cam.K[f, 0, 2], cam.K[f, 1, 2]]
            res.append(((uv - T.obs) * T.n).sum(1))
        r = np.concatenate(res)
        print('refine', ref, ob.name, 'signed outline residual at GT: mean %+.2f px, median %+.2f, |med| %.2f' % (r.mean(), np.median(r), np.median(np.abs(r))))
