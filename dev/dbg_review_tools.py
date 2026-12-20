"""Run shape_diff + check sheets on the synthetic clip at the TRUE poses (expect: no differences, lines on edges),
and optionally at a solved result (dev/_solved_<name>.npz)."""
import sys, os, numpy as np, cv2
sys.path.insert(0, 'dev')
from harness import build
from motiontrack.camera import rvec_of
from motiontrack.validate.shape_diff import shape_differences, describe
from motiontrack.validate.checkframes import check_sheets
cfg, cam, sobjs, anchors, gray, frames = build(sys.argv[1])
mode = sys.argv[2] if len(sys.argv) > 2 else 'gt'
base = os.path.dirname(os.path.abspath(sys.argv[1])); cache = os.path.normpath(os.path.join(base, cfg.get('cache', 'cache')))
rgb = np.load(os.path.join(cache, [f for f in os.listdir(cache) if f.startswith('frames_')][0]))
masks = np.load(os.path.join(cache, 'masks.npy'))
res, objs = {}, []
for so in sobjs:
    ob = so.mesh; objs.append(ob)
    if mode == 'gt':
        gt = np.load(f'cache/synth/gt_{ob.name}.npy')
        rv, tv = [], []
        for i in range(len(frames)):
            r, t, s = cam.pose_from_world_rows(i, gt[i]); rv.append(r); tv.append(t)
        res[ob.name] = dict(rv=np.array(rv), tv=np.array(tv))
    else:
        d = np.load(f'dev/_solved_{ob.name}.npz')
        res[ob.name] = dict(rv=np.array([rvec_of(R) for R in d['R']]), tv=d['t'])
sd = shape_differences(cam, objs, res, masks, frames)
print('\n'.join(describe(sd)))
ps = check_sheets(cam, objs, res, rgb, frames, [138, 177, 216], f'dev/_check_{mode}')
print(ps)
