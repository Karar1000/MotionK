import sys, numpy as np
sys.path.insert(0, 'dev')
from harness import build
cfg, cam, objs, anchors, gray, frames = build(sys.argv[1])
W, H = cfg['work_size']
gts = [np.load(f'cache/synth/gt_{ob.name}.npy') for ob in objs]
for i in range(len(frames)):
    ms, ds = [], []
    for ob, gt in zip(objs, gts):
        r, t, s = cam.pose_from_world_rows(i, gt[i])
        ms.append(ob.mesh.mask(cam.K[i], r, t, W, H) > 0)
    ov = (ms[0] & ms[1]).sum()
    if ov or i % 6 == 0:
        print(frames[i], 'overlap px', ov, 'areas', ms[0].sum(), ms[1].sum())
