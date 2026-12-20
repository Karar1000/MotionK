"""Image-space error of a solved pose vs ground truth, over the VISIBLE part only."""
import sys, numpy as np
sys.path.insert(0, 'dev')
from harness import build
from motiontrack.camera import rodrigues, rvec_of
from motiontrack.solve.scene import proj_jac
name = sys.argv[2]
cfg, cam, objs, anchors, gray, frames = build(sys.argv[1], objs_sel=[name])
ob = objs[0]; W, H = cfg['work_size']
gt = np.load(f'cache/synth/gt_{name}.npy'); d = np.load(f'dev/_solved_{name}.npz')
V = ob.V0[::7]
res = []
for f in range(0, len(frames), 6):
    r, t, s = cam.pose_from_world_rows(f, gt[f]); Rg = rodrigues(r)
    uvg, _ = proj_jac(cam.K[f], s * V @ Rg.T + t)
    uve, _ = proj_jac(cam.K[f], s * V @ d['R'][f].T + d['t'][f])
    # visible: inside frame and front-facing-ish via mask
    m = ob.mesh.mask(cam.K[f], r, t, W, H) > 0
    ins = (uvg[:, 0] >= 0) & (uvg[:, 0] < W) & (uvg[:, 1] >= 0) & (uvg[:, 1] < H)
    ins[ins] &= m[uvg[ins, 1].astype(int), uvg[ins, 0].astype(int)]
    e = np.linalg.norm(uve[ins] - uvg[ins], axis=1)
    print(frames[f], 'visible-region px err med %.2f p90 %.2f max %.2f' % (np.median(e), np.percentile(e, 90), e.max()), '| rot err %.2fdeg' % np.degrees(np.linalg.norm(rvec_of(d['R'][f] @ Rg.T))))
