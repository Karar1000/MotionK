"""Build a Scene from a run config's caches (no tracking), for fast solver debugging."""
import sys, os, json, time, numpy as np, cv2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from motiontrack.camera import Camera, rodrigues, rvec_of
from motiontrack.mesh import load_obj, MeshObject
from motiontrack.solve.scene import Scene, Obj

def build(cfg_path, lattice=None, objs_sel=None):
    cfg = json.load(open(cfg_path)); base = os.path.dirname(os.path.abspath(cfg_path))
    P = lambda p: p if os.path.isabs(p) else os.path.normpath(os.path.join(base, p))
    cache = P(cfg.get('cache', 'cache'))
    f0, f1 = cfg['frames']; frames = list(range(f0, f1 + 1)); Fn = len(frames)
    W, H = cfg['work_size']
    cc = cfg['camera']; C = np.load(P(cc['npz']))[cc['key']]
    cam = Camera.from_gl_rows(C, W, H, *cc['tan_half'])
    V, Fc = load_obj(P(cfg['mesh']['obj'])); pid = np.load(P(cfg['mesh']['part_ids']))
    masks = np.load(os.path.join(cache, 'masks.npy'))
    fr = [f for f in os.listdir(cache) if f.startswith('frames_')]
    rgb = np.load(os.path.join(cache, fr[0])) if fr else None
    gray = np.stack([cv2.cvtColor(im, cv2.COLOR_RGB2GRAY) for im in rgb]) if rgb is not None else None
    sobjs, anchors = [], []
    for j, oc in enumerate(cfg['objects']):
        if objs_sel and oc['name'] not in objs_sel: continue
        fsel = (pid[Fc] == oc['part']).all(1)
        Mi = np.load(P(oc['init']['npz']))[oc['init']['key']]
        sref = float(np.cbrt(np.linalg.det(Mi[frames.index(oc.get('scale_from_frame', f0))][:3, :3])))
        ob = MeshObject(oc['name'], V, Fc[fsel], scale=sref)
        R0 = np.zeros((Fn, 3, 3)); t0 = np.zeros((Fn, 3))
        for i in range(Fn):
            r, tt, si = cam.pose_from_world_rows(i, Mi[i]); R0[i] = rodrigues(r); t0[i] = tt * (sref / si)
        typ = os.environ.get('TRK', cfg['trackers'][0]['type']); d = np.load(os.path.join(cache, f'tracks_{typ}_{oc["name"]}.npz'))
        sobjs.append(Obj(ob, masks[j], R0, t0, d['tracks'], d['conf'], d['seed'], lattice_dims=lattice))
        anchors.append(frames.index(oc.get('anchor', f1)))
    return cfg, cam, sobjs, anchors, gray, frames
