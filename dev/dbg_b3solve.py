import sys, json, time, os, numpy as np
sys.path.insert(0, 'dev')
from harness import build
from motiontrack.solve.scene import Scene
from motiontrack.camera import rvec_of
from motiontrack.validate.checkframes import check_sheets
kw = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {}
tag = sys.argv[2] if len(sys.argv) > 2 else 'b3'
cfg, cam, sobjs, anchors, gray, frames = build('configs/beat3.json')
sc = Scene(sobjs, cam.K, gray=gray, log=print)
t0 = time.time()
sc.solve(anchors, **kw)
print('solved', round(time.time() - t0), 's')
res = {}
for ob in sobjs:
    st = sc.stats(ob)
    np.savez(f'dev/_{tag}_solved_{ob.name}.npz', R=ob.R, t=ob.t)
    res[ob.name] = dict(rv=np.array([rvec_of(R) for R in ob.R]), tv=ob.t.copy())
    for i in range(0, ob.F, 6):
        x = st[i]; print(ob.name, frames[i], 'trk', x.get('trk_med'), 'n', x.get('trk_n'), 'sil', x.get('sil_med'), 'edge', x.get('edge_med'))
rgb = np.load('cache/b3/frames_1430942073.npy', mmap_mode='r')
check_sheets(cam, [o.mesh for o in sobjs], res, rgb, frames, [138, 165, 188, 216], f'dev/_{tag}_check')
print('sheets in', f'dev/_{tag}_check')
