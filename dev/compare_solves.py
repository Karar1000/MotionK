"""Score several saved solves with ONE yardstick (mask outlines, tracks, creases, IoU), split by frame range.
usage: python dev/compare_solves.py configs/beat3.json name=path.npz [name=path.npz ...]"""
import sys, os, json, numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import build
from motiontrack.camera import rodrigues
from motiontrack.solve.scene import Scene

def iou(a, b):
    a, b = a > 0, b > 0
    u = (a | b).sum()
    return float((a & b).sum() / u) if u else 1.0

cfgp, runs = sys.argv[1], [a.split('=', 1) for a in sys.argv[2:]]
cfg0 = json.load(open(cfgp)); scfg = cfg0.get('solve', {})
cfg, cam, sobjs, anchors, gray, frames = build(cfgp, lattice=tuple(scfg['lattice']) if scfg.get('lattice') else None)
cache = os.path.join(os.path.dirname(os.path.abspath(cfgp)), cfg.get('cache', 'cache'))
masks = np.load(os.path.join(cache, 'masks.npy'))
rW, rH = 854, 480
camr = cam.resized(rW, rH)
ranges = {'all': range(len(frames)), 'clean f140-165': range(frames.index(140), frames.index(165) + 1),
          'dust f175-200': range(frames.index(175), frames.index(200) + 1)}
table = {}
for name, path in runs:
    res = np.load(path, allow_pickle=True)['results'].item()
    for so in sobjs:
        r = res[so.name]
        so.R = np.array([rodrigues(v) for v in r['rv']]); so.t = r['tv'].copy()
        if so.lat is not None and r.get('lattice') is not None:
            so.lat.D = r['lattice'].copy(); so.refresh_mesh()
    sc = Scene(sobjs, cam.K, gray=gray, focal=False, log=lambda *a, **k: None, **scfg.get('params', {}))
    sc.sig_track, sc.sig_sil, sc.gate, sc.edge_search = 1.5, 1.5, 10, 4
    sc.region = False                                   # same mask-outline evidence for every run
    for j, so in enumerate(sobjs):
        sc.lift(so); sc.update_sil(so); sc.update_edges(so); sc.intersect(so)
        st = sc.stats(so)
        so.mesh.set_deformed(so.V0)                     # IoU with the real (undeformed) mesh, like the review
        ious = []
        for i in range(len(frames)):
            m = so.mesh.mask(camr.K[i], res[so.name]['rv'][i], res[so.name]['tv'][i], rW, rH)
            th = (np.asarray(__import__('cv2').resize(masks[j, i], (rW, rH), interpolation=3)) > 127).astype(np.uint8) * 255
            ious.append(iou(m, th))
        for lab, rng in ranges.items():
            g = lambda k: [st[i][k] for i in rng if k in st[i]]
            table[(name, so.name, lab)] = (np.median(g('sil_med')), np.median(g('trk_med')), np.median(g('edge_med')),
                                           np.mean([ious[i] for i in rng]), np.min([ious[i] for i in rng]))
print(f'{"run":10s} {"object":7s} {"frames":15s} {"outline px":>10s} {"track px":>9s} {"crease px":>9s} {"IoU mean":>9s} {"IoU min":>8s}')
for (name, ob, lab), v in table.items():
    print(f'{name:10s} {ob:7s} {lab:15s} {v[0]:10.2f} {v[1]:9.2f} {v[2]:9.2f} {v[3]:9.3f} {v[4]:8.3f}')
