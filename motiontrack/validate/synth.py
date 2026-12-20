"""Synthetic ground truth for the rigid tracker.

  python -m motiontrack.validate.synth make     configs/synth.json
  python -m motiontrack.validate.synth evaluate configs/synth.json

`make` takes the meshes, camera and initial (guess) poses of a real shot config, perturbs the
poses along smooth random paths (turn, tilt, spin about the long axis, slide, depth), renders the
parts with a procedural wood texture that changes over time (stripes -> blotches, standing in for
sanding), and writes frames plus a config that starts the tracker from the UNPERTURBED guess.
`evaluate` compares the tracker's motion JSON with the ground truth.
"""
import os
import sys
import json
import argparse
import numpy as np
import cv2
import trimesh

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.normpath(os.path.join(HERE, '..', '..')))
from motiontrack.camera import Camera, rodrigues, rvec_of          # noqa: E402
from motiontrack.mesh import load_obj, MeshObject                   # noqa: E402
from motiontrack import motion_io                                   # noqa: E402


# ---------------------------------------------------------------------- procedural texture
def _hash(ix, iy, iz, seed):
    h = (ix * 73856093) ^ (iy * 19349663) ^ (iz * 83492791) ^ (seed * 2654435761)
    h = (h ^ (h >> 13)) * 1274126177
    return ((h ^ (h >> 16)) & 0xFFFF) / 65535.0


def value_noise(P, freq, seed=0):
    Q = P * freq
    i = np.floor(Q).astype(np.int64)
    fr = Q - i
    u = fr * fr * (3 - 2 * fr)
    out = 0
    for dx in (0, 1):
        for dy in (0, 1):
            for dz in (0, 1):
                w = (u[:, 0] if dx else 1 - u[:, 0]) * (u[:, 1] if dy else 1 - u[:, 1]) * (u[:, 2] if dz else 1 - u[:, 2])
                out = out + w * _hash(i[:, 0] + dx, i[:, 1] + dy, i[:, 2] + dz, seed)
    return out


def fbm(P, freq, octaves=4, seed=0):
    a, s, n = 0.5, 0.0, 0.0
    for o in range(octaves):
        s += a * value_noise(P, freq * 2 ** o, seed + o)
        n += a
        a *= 0.5
    return s / n


def wood(Pobj, k):
    """Object-space albedo (n,3) in [0,1]. k in [0,1]: 0 = saw lines, 1 = sanded blotches."""
    warp = fbm(Pobj, 30.0, 3, 1)
    grain = 0.5 + 0.5 * np.sin(2 * np.pi * (Pobj[:, 0] * 260 + Pobj[:, 2] * 260 + warp * 3.0))
    saw = (np.sin(2 * np.pi * (Pobj[:, 1] * 90 + Pobj[:, 0] * 40)) > 0.6).astype(float)
    a = 0.72 + 0.12 * grain - 0.18 * saw
    blot = fbm(Pobj + 3.1, 45.0, 4, 7)
    spots = np.clip((blot - 0.55) * 6, 0, 1)
    b = 0.85 + 0.25 * (fbm(Pobj, 160.0, 3, 11) - 0.5) - 0.35 * spots
    v = (1 - k) * a + k * b
    base = np.array([0.86, 0.66, 0.46])
    return np.clip(v[:, None] * base[None], 0, 1)


# ---------------------------------------------------------------------- rendering
def render_frame(objs, Rs, ts, K, W, H, k_tex, light=np.array([-0.4, -0.6, -0.7])):
    """objs: list of MeshObject; Rs, ts: object->camera per object. Returns rgb uint8, id mask."""
    light = light / np.linalg.norm(light)
    Vs, Fs, off = [], [], 0
    for ob, R, t in zip(objs, Rs, ts):
        Vs.append(ob.scale * ob.V @ R.T + t); Fs.append(ob.F + off); off += len(ob.V)
    tm = trimesh.Trimesh(np.concatenate(Vs), np.concatenate(Fs), process=False)
    ntri = np.cumsum([0] + [len(o.F) for o in objs])
    uv = []
    for V in Vs:
        p = V[:, :2] / V[:, 2:3] * [K[0, 0], K[1, 1]] + [K[0, 2], K[1, 2]]
        uv.append(p)
    uv = np.concatenate(uv)
    x0, y0 = np.floor(np.clip(uv.min(0), 0, [W - 1, H - 1])).astype(int)
    x1, y1 = np.ceil(np.clip(uv.max(0), 0, [W - 1, H - 1])).astype(int)
    gy, gx = np.mgrid[y0:y1 + 1, x0:x1 + 1]
    pix = np.c_[gx.ravel(), gy.ravel()].astype(float)
    d = np.c_[(pix[:, 0] - K[0, 2]) / K[0, 0], (pix[:, 1] - K[1, 2]) / K[1, 1], np.ones(len(pix))]
    d /= np.linalg.norm(d, axis=1, keepdims=True)
    loc, ri, ti = tm.ray.intersects_location(np.zeros_like(d), d, multiple_hits=False)
    # background: soft vertical grey gradient
    yy = np.linspace(0, 1, H)[:, None, None]
    img = np.broadcast_to((0.62 + 0.25 * yy) * np.ones((1, W, 3)), (H, W, 3)).copy()
    ids = np.zeros((H, W), np.uint8)
    obj_of = np.searchsorted(ntri, ti, side='right') - 1
    fn = tm.face_normals[ti]
    fn[(fn * d[ri]).sum(1) > 0] *= -1
    for j, (ob, R, t) in enumerate(zip(objs, Rs, ts)):
        s = obj_of == j
        if not s.any():
            continue
        Pobj = ((loc[s] - t) @ R) / ob.scale
        alb = wood(Pobj, k_tex)
        sh = 0.45 + 0.75 * np.clip(fn[s] @ light, 0, 1)   # light = direction towards the light
        col = np.clip(alb * sh[:, None], 0, 1)
        px = pix[ri[s]].astype(int)
        img[px[:, 1], px[:, 0]] = col
        ids[px[:, 1], px[:, 0]] = j + 1
    img = np.clip(img + np.random.default_rng(int(k_tex * 1e6)).normal(0, 0.008, img.shape), 0, 1)
    return (img * 255).astype(np.uint8), ids


def smooth_path(F, amp, rng, n=3):
    t = np.linspace(0, 1, F)
    out = np.zeros(F)
    for _ in range(n):
        f = rng.uniform(0.3, 1.4); ph = rng.uniform(0, 2 * np.pi)
        out += np.sin(2 * np.pi * f * t + ph) * rng.uniform(0.4, 1.0)
    return amp * out / n


def _gl_camera_rows(Fn, pos=(0.0, 0.0, 2.3)):
    """Stationary GL camera->world 4x4 row matrices at `pos`, looking down -Z."""
    C = np.repeat(np.eye(4)[None], Fn, 0)
    C[:, 3, :3] = np.asarray(pos, dtype=np.float64)
    return C


def _const_world_rows(Fn, rvec_deg=(0.0, 0.0, 0.0), pos=(0.0, 0.0, 0.0), scale=1.0):
    """Constant 4x4 object->world row matrices from Euler/axis-angle degrees, position, and scale."""
    Rw = rodrigues(np.radians(np.asarray(rvec_deg, dtype=np.float64)))
    M = np.eye(4)
    M[:3, :3] = (float(scale) * Rw).T
    M[3, :3] = np.asarray(pos, dtype=np.float64)
    return np.repeat(M[None], Fn, 0)


def make(cfg_path):
    cfg = json.load(open(cfg_path))
    base = os.path.dirname(os.path.abspath(cfg_path))
    P = lambda p: p if os.path.isabs(p) else os.path.normpath(os.path.join(base, p))
    if 'from' in cfg['synth']:
        src = json.load(open(P(cfg['synth']['from'])))
        sbase = os.path.dirname(P(cfg['synth']['from']))
    else:
        src = cfg
        sbase = base
    SP = lambda p: p if os.path.isabs(p) else os.path.normpath(os.path.join(sbase, p))
    f0, f1 = src['frames']; frames = list(range(f0, f1 + 1)); Fn = len(frames)
    W, H = src['work_size']
    out_dir = P(cfg['synth']['out_dir']); os.makedirs(out_dir, exist_ok=True)
    if 'npz' in src['camera']:
        C = np.load(SP(src['camera']['npz']))[src['camera']['key']]
    else:
        C = _gl_camera_rows(Fn, src['camera'].get('pos', (0.0, 0.0, 2.3)))
    cam = Camera.from_gl_rows(C, W, H, *src['camera']['tan_half'])
    V, Fc = load_obj(SP(src['mesh']['obj']))
    if 'part_ids' in src['mesh']:
        part_ids_path = SP(src['mesh']['part_ids'])
        pid = np.load(part_ids_path)
    else:
        pid = np.zeros(len(V), dtype=np.int32)
        part_ids_path = os.path.join(out_dir, 'part_ids.npy')
        np.save(part_ids_path, pid)
    rng = np.random.default_rng(cfg['synth'].get('seed', 1))
    amp_rot = np.radians(cfg['synth'].get('amp_rot_deg', [6, 6, 9]))   # turn, tilt, spin
    amp_pos = np.array(cfg['synth'].get('amp_pos_m', [0.01, 0.01, 0.04]))
    objs, guesses, gts = [], {}, {}
    for oc in src['objects']:
        if 'npz' in oc['init']:
            Mi = np.load(SP(oc['init']['npz']))[oc['init']['key']]
        else:
            Mi = _const_world_rows(Fn, oc['init'].get('rvec_deg', (0, 0, 0)),
                                   oc['init'].get('pos', (0, 0, 0)), oc['init'].get('scale', 1.0))
        sref = float(np.cbrt(np.linalg.det(Mi[frames.index(oc.get('scale_from_frame', f0))][:3, :3])))
        ob = MeshObject(oc['name'], V, Fc[(pid[Fc] == oc['part']).all(1)], scale=sref)
        c = ob.V.mean(0)
        Rg, tg = [], []
        paths = [smooth_path(Fn, a, rng) for a in amp_rot] + [smooth_path(Fn, a, rng) for a in amp_pos]
        # rotation perturbation in the object's own frame (so "spin" is about its long axis y)
        rows_guess, rows_gt = [], []
        for i in range(Fn):
            r, t, si = cam.pose_from_world_rows(i, Mi[i])
            t = t * (sref / si)
            R = rodrigues(r)
            rows_guess.append(cam.world_rows(i, r, t, sref))
            dRo = rodrigues([paths[1][i], paths[2][i], paths[0][i]])     # x tilt, y spin, z turn
            Rn = R @ dRo
            pc = sref * R @ c + t + np.array([paths[3][i], paths[4][i], paths[5][i]])
            tn = pc - sref * Rn @ c
            Rg.append(Rn); tg.append(tn)
            rows_gt.append(cam.world_rows(i, rvec_of(Rn), tn, sref))
        objs.append(ob); guesses[oc['name']] = np.array(rows_guess); gts[oc['name']] = (np.array(Rg), np.array(tg))
        np.save(os.path.join(out_dir, f'gt_{oc["name"]}.npy'), np.array(rows_gt))
    np.savez(os.path.join(out_dir, 'guess.npz'), C=C, **{k: v for k, v in guesses.items()})
    for i, f in enumerate(frames):
        k = np.clip((i - 0.25 * Fn) / (0.5 * Fn), 0, 1)
        img, ids = render_frame(objs, [gts[o.name][0][i] for o in objs], [gts[o.name][1][i] for o in objs],
                                cam.K[i], W, H, k)
        cv2.imwrite(os.path.join(out_dir, f'f{f:03d}.png'), img[:, :, ::-1])
        if i % 10 == 0:
            print('rendered', f, flush=True)
    # tracker config for the synthetic shot (starts from the unperturbed guess)
    run = dict(src)
    run.pop('synth', None)
    run['footage'] = {'pattern': os.path.join(out_dir, 'f{f:03d}.png')}
    run['camera'] = {'npz': os.path.join(out_dir, 'guess.npz'), 'key': 'C', 'tan_half': src['camera']['tan_half']}
    run['mesh'] = {'obj': SP(src['mesh']['obj']), 'part_ids': part_ids_path}
    run['objects'] = [dict(oc, init={'npz': os.path.join(out_dir, 'guess.npz'), 'key': oc['name']})
                      for oc in src['objects']]
    run['cache'] = os.path.join(out_dir, 'cache')
    run['out'] = {'motion': os.path.join(out_dir, 'motion.json'), 'review_dir': os.path.join(out_dir, 'review'),
                  'video': os.path.join(out_dir, 'review.mp4'), 'review_size': [854, 480]}
    run.pop('export', None)
    run['key'] = cfg.get('key', src.get('key', {}))
    json.dump(run, open(os.path.join(out_dir, 'run.json'), 'w'), indent=1)
    print('wrote', os.path.join(out_dir, 'run.json'))


def rot_err_deg(Ra, Rb):
    return np.degrees(np.linalg.norm(rvec_of(Ra.T @ Rb)))


def evaluate(cfg_path):
    cfg = json.load(open(cfg_path))
    base = os.path.dirname(os.path.abspath(cfg_path))
    P = lambda p: p if os.path.isabs(p) else os.path.normpath(os.path.join(base, p))
    out_dir = P(cfg['synth']['out_dir'])
    run = json.load(open(os.path.join(out_dir, 'run.json')))
    doc = motion_io.load(run['out']['motion'])
    W, H = run['work_size']
    C = np.load(run['camera']['npz'])['C']
    cam = Camera.from_gl_rows(C, W, H, *run['camera']['tan_half'])
    V, Fc = load_obj(run['mesh']['obj']); pid = np.load(run['mesh']['part_ids'])
    report = {}
    for oc in run['objects']:
        name = oc['name']
        gt = np.load(os.path.join(out_dir, f'gt_{name}.npy'))
        est = np.asarray(doc['objects'][name]['world_rows']).reshape(-1, 4, 4)
        guess = np.load(os.path.join(out_dir, 'guess.npz'))[name]
        ob = MeshObject(name, V, Fc[(pid[Fc] == oc['part']).all(1)])
        sub = ob.V[::50]
        rows = []
        for i in range(len(gt)):
            Ag, Ae, A0 = gt[i][:3, :3].T, est[i][:3, :3].T, guess[i][:3, :3].T
            sg, se = np.cbrt(np.linalg.det(Ag)), np.cbrt(np.linalg.det(Ae))
            Rg, Re, R0 = Ag / sg, Ae / se, A0 / np.cbrt(np.linalg.det(A0))
            dR = Rg.T @ Re                                  # error in the object's own frame
            w = rvec_of(dR)
            # reprojection of mesh points
            def pr(M):
                Xw = np.c_[sub, np.ones(len(sub))] @ M
                r, t, s = cam.pose_from_world_rows(i, np.eye(4))
                Xc = Xw[:, :3] @ cam.R_wc[i].T + cam.t_wc[i]
                return Xc[:, :2] / Xc[:, 2:3] * [cam.K[i, 0, 0], cam.K[i, 1, 1]] + [cam.K[i, 0, 2], cam.K[i, 1, 2]]
            ug, ue, u0 = pr(gt[i]), pr(est[i]), pr(guess[i])
            inside = (ug[:, 0] >= 0) & (ug[:, 0] < W) & (ug[:, 1] >= 0) & (ug[:, 1] < H)
            rows.append(dict(rot=np.degrees(np.linalg.norm(w)), spin=abs(np.degrees(w[1])),
                             rot0=rot_err_deg(Rg, R0),
                             pos_mm=1000 * np.linalg.norm(gt[i][3, :3] - est[i][3, :3]),
                             px=float(np.median(np.linalg.norm(ug - ue, axis=1)[inside])) if inside.any() else np.nan,
                             px0=float(np.median(np.linalg.norm(ug - u0, axis=1)[inside])) if inside.any() else np.nan))
        agg = {k: (float(np.median([r[k] for r in rows])), float(np.max([r[k] for r in rows]))) for k in rows[0]}
        report[name] = agg
        print(f'{name}: rotation err median {agg["rot"][0]:.3f} max {agg["rot"][1]:.3f} deg '
              f'(guess {agg["rot0"][0]:.2f})  spin median {agg["spin"][0]:.3f} max {agg["spin"][1]:.3f}  '
              f'pos median {agg["pos_mm"][0]:.2f} mm  reproj median {agg["px"][0]:.2f} max {agg["px"][1]:.2f} px '
              f'(guess {agg["px0"][0]:.1f})')
    json.dump(report, open(os.path.join(out_dir, 'eval.json'), 'w'), indent=1)
    return report





def gt_tracks(run, out_dir, name, part, pts_by_q):
    """Ground-truth image positions of query points: ray-cast with the true pose at the query frame,
    project with the true pose at every frame. NaN where the point faces away or leaves the frame."""
    W, H = run['work_size']
    C = np.load(run['camera']['npz'])['C']
    cam = Camera.from_gl_rows(C, W, H, *run['camera']['tan_half'])
    V, Fc = load_obj(run['mesh']['obj']); pid = np.load(run['mesh']['part_ids'])
    gt = np.load(os.path.join(out_dir, f'gt_{name}.npy'))
    ob = MeshObject(name, V, Fc[(pid[Fc] == part).all(1)])
    out = []
    for q, pts in pts_by_q.items():
        r, t, s = cam.pose_from_world_rows(q, gt[q]); ob.scale = s
        X, Nn = ob.raycast(cam.K[q], r, t, pts)
        T = np.full((len(pts), len(gt), 2), np.nan)
        for f in range(len(gt)):
            r, t, s = cam.pose_from_world_rows(f, gt[f])
            R = rodrigues(r)
            Xc = s * X @ R.T + t
            uv = Xc[:, :2] / Xc[:, 2:3] * [cam.K[f, 0, 0], cam.K[f, 1, 1]] + [cam.K[f, 0, 2], cam.K[f, 1, 2]]
            v = Xc @ (Nn @ R.T).T if False else ((Nn @ R.T) * Xc).sum(1)
            ok = np.isfinite(uv[:, 0]) & (np.abs(v) > 0)
            # front-facing w.r.t. the orientation seen at the query frame
            T[ok, f] = uv[ok]
        # facing test: sign at query vs sign at f
        r, t, s = cam.pose_from_world_rows(q, gt[q]); Rq = rodrigues(r)
        sq = np.sign(((Nn @ Rq.T) * (s * X @ Rq.T + t)).sum(1))
        for f in range(len(gt)):
            r, t, s = cam.pose_from_world_rows(f, gt[f]); R = rodrigues(r)
            sf = np.sign(((Nn @ R.T) * (s * X @ R.T + t)).sum(1))
            T[sf != sq, f] = np.nan
        inside = (T[..., 0] >= 0) & (T[..., 0] < W) & (T[..., 1] >= 0) & (T[..., 1] < H)
        T[~inside] = np.nan
        out.append(T)
    return np.concatenate(out)


def track_accuracy(cfg_path, providers=('cowtracker', 'alltracker'), query=(0, 39, 78), grid_step=10):
    """Run point trackers on the synthetic frames from the same query points and score them
    against ground truth, alone and in consensus."""
    import time
    cfg = json.load(open(cfg_path))
    base = os.path.dirname(os.path.abspath(cfg_path))
    P = lambda p: p if os.path.isabs(p) else os.path.normpath(os.path.join(base, p))
    out_dir = P(cfg['synth']['out_dir'])
    run = json.load(open(os.path.join(out_dir, 'run.json')))
    from motiontrack.frames import FrameSource
    from motiontrack.providers.query import query_points
    from motiontrack.providers import cowtracker, alltracker
    from motiontrack.providers.consensus import consensus
    f0, f1 = run['frames']; frames = list(range(f0, f1 + 1))
    W, H = run['work_size']
    fs = FrameSource(frames, pattern=run['footage']['pattern'], size=(W, H), cache_dir=run['cache'])
    rgb = fs.load_all()
    masks = np.load(os.path.join(run['cache'], 'masks.npy'))
    rep = {}
    for j, oc in enumerate(run['objects']):
        pts = {q: query_points(masks[j, q], grid_step, 4) for q in query}
        G = gt_tracks(run, out_dir, oc['name'], oc['part'], pts)
        res = {}
        for prov in providers:
            cp = os.path.join(out_dir, f'trk_{prov}_{oc["name"]}_g{grid_step}.npz')
            if os.path.exists(cp):
                d = np.load(cp); res[prov] = (d['T'], d['C']); continue
            mod = cowtracker if prov == 'cowtracker' else alltracker
            t = time.time()
            T, Cf, _ = mod.tracks(rgb, masks[j], list(query), points=pts, log=lambda *a: None)
            res[prov] = (T, Cf)
            np.savez(cp, T=T, C=Cf)
            print(f'  {oc["name"]} {prov}: {time.time() - t:.0f}s', flush=True)
            # one model on the GPU at a time
            import torch
            cowtracker._MODEL = None
            alltracker._model = None
            torch.cuda.empty_cache()
        if len(providers) == 2:
            (A, cA), (B, cB) = res[providers[0]], res[providers[1]]
            for tol in (1.0, 1.5, 3.0):
                for strict in (True, False):
                    Cn, cc, st = consensus(A, cA, B, cB, tol=tol, strict=strict)
                    res[f'consensus tol {tol}{" strict" if strict else ""}'] = (Cn, cc)
        rep[oc['name']] = {}
        for k, (T, Cf) in res.items():
            m = np.isfinite(T[..., 0]) & np.isfinite(G[..., 0])
            e = np.linalg.norm(T[m] - G[m], axis=1)
            cover = m.sum() / max(1, np.isfinite(G[..., 0]).sum())
            rep[oc['name']][k] = dict(median=float(np.median(e)), p90=float(np.percentile(e, 90)),
                                      within1=float((e < 1).mean()), within3=float((e < 3).mean()),
                                      over10=float((e > 10).mean()), coverage=float(cover))
            r = rep[oc['name']][k]
            print(f'{oc["name"]:7s} {k:28s} median {r["median"]:.2f}px p90 {r["p90"]:.2f} <1px {r["within1"]:.2f} '
                  f'<3px {r["within3"]:.2f} >10px {r["over10"]:.3f} coverage {r["coverage"]:.2f}', flush=True)
    json.dump(rep, open(os.path.join(out_dir, 'track_accuracy.json'), 'w'), indent=1)


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['make', 'evaluate', 'tracks'])
    ap.add_argument('config')
    a = ap.parse_args()
    {'make': make, 'evaluate': evaluate, 'tracks': track_accuracy}[a.cmd](a.config)
