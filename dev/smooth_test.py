"""Fit each part's solved motion with a smooth cubic B-spline (robust), compare fit to the masks and jumpiness."""
import sys, os, json, numpy as np
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from scipy.interpolate import make_lsq_spline
from motiontrack.camera import Camera, rodrigues, rvec_of
from motiontrack.mesh import load_obj, MeshObject

def spline_fit(y, step, w=None, iters=4, k=3):
    F = len(y); x = np.arange(F, dtype=float)
    inner = np.arange(step, F - 1, step, dtype=float)
    t = np.r_[[0.0] * (k + 1), inner, [F - 1.0] * (k + 1)]
    w = np.ones(F) if w is None else w.copy()
    for _ in range(iters):
        s = make_lsq_spline(x, y, t, k=k, w=w)
        r = np.linalg.norm(y - s(x), axis=1); c = 1.4826 * np.median(r) + 1e-12
        w = 1.0 / np.maximum(1.0, r / (2.5 * c))          # Huber: down-weight outlier frames
    return s(x)

def smooth_poses(rv, tv, step):
    R = np.array([rodrigues(v) for v in rv]); m = len(R) // 2
    lr = np.array([rvec_of(Ri @ R[m].T) for Ri in R])
    lr_s = spline_fit(lr, step); t_s = spline_fit(tv, step)
    rv_s = np.array([rvec_of(rodrigues(a) @ R[m]) for a in lr_s])
    return rv_s, t_s

def jumps(rv, tv):
    R = np.array([rodrigues(v) for v in rv])
    w = np.array([np.degrees(np.linalg.norm(rvec_of(R[i + 1] @ R[i].T))) for i in range(len(R) - 1)])
    v = np.linalg.norm(np.diff(tv, axis=0), axis=1) * 1000
    return np.abs(np.diff(w)).max(), np.abs(np.diff(v)).max()

if __name__ == '__main__':
    cfgp = sys.argv[1] if len(sys.argv) > 1 else 'configs/beat3.json'
    cfg = json.load(open(cfgp)); base = os.path.dirname(os.path.abspath(cfgp))
    P = lambda p: p if os.path.isabs(p) else os.path.normpath(os.path.join(base, p))
    cache = P(cfg.get('cache', 'cache')); W, H = cfg['work_size']
    cc = cfg['camera']; C = np.load(P(cc['npz']))[cc['key']]; cam = Camera.from_gl_rows(C, W, H, *cc['tan_half'])
    V, Fc = load_obj(P(cfg['mesh']['obj'])); pid = np.load(P(cfg['mesh']['part_ids']))
    masks = np.load(os.path.join(cache, 'masks.npy'))
    res = np.load(os.path.join(cache, 'solve.npz'), allow_pickle=True)['results'].item()
    for j, oc in enumerate(cfg['objects']):
        r = res[oc['name']]; s = r.get('scale')
        f0 = cfg['frames'][0]; Mi = np.load(P(oc['init']['npz']))[oc['init']['key']]
        sref = float(np.cbrt(np.linalg.det(Mi[oc.get('scale_from_frame', f0) - f0][:3, :3])))
        ob = MeshObject(oc['name'], V, Fc[(pid[Fc] == oc['part']).all(1)], scale=sref)
        Kf = lambda f: cam.K[f] if np.ndim(cam.K) == 3 else cam.K
        def ious(rv, tv):
            out = []
            for f in range(len(rv)):
                m = ob.mask(Kf(f), rv[f], tv[f], W, H) > 0; g = masks[j][f] > 0
                out.append((m & g).sum() / max(1, (m | g).sum()))
            return np.array(out)
        base_i = ious(r['rv'], r['tv'])
        print(oc['name'], 'scale', ob.scale)
        print(f'  per-frame : IoU mean {base_i.mean():.4f} min {base_i.min():.3f}  jumps rot {jumps(r["rv"], r["tv"])[0]:.2f} deg/f  move {jumps(r["rv"], r["tv"])[1]:.1f} mm/f')
        for step in map(int, os.environ.get('STEPS', '3,4,6,8').split(',')):
            rv_s, t_s = smooth_poses(r['rv'], r['tv'], step); i_s = ious(rv_s, t_s); jr, jm = jumps(rv_s, t_s)
            worst = np.argsort(i_s - base_i)[:3]
            print(f'  knots/{step}f: IoU mean {i_s.mean():.4f} min {i_s.min():.3f}  jumps rot {jr:.2f} deg/f  move {jm:.1f} mm/f  '
                  f'worst loss {[(138 + int(f), round(float(i_s[f] - base_i[f]), 3)) for f in worst]}')
