import sys, numpy as np
sys.path.insert(0, 'dev')
from harness import build
from motiontrack.camera import rodrigues, rvec_of
cfg, cam, objs, anchors, gray, frames = build(sys.argv[1])
W, H = cfg['work_size']
for j, ob in enumerate(objs):
    gt = np.load(f'cache/synth/gt_{ob.name}.npy')
    for i in range(0, len(frames), 3):
        r, t, s = cam.pose_from_world_rows(i, gt[i])
        m = ob.mesh.mask(cam.K[i], r, t, W, H) > 0
        mm = ob.img_ct[i]  # unused
        import numpy as _n
        M = np.load('cache/synth/cache/masks.npy', mmap_mode='r')[j, i] > 0
        inter = (m & M).sum(); uni = (m | M).sum()
        print(ob.name, frames[i], 'IoU gt-mask %.3f' % (inter / max(uni, 1)), 'missing %d extra %d' % ((m & ~M).sum(), (M & ~m).sum()))
