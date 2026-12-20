"""Rigid 3D object tracking from a config file.

    python track3d.py configs/beat3.json [--stage all|tracks|solve|review]

Config (paths relative to the config file's folder unless absolute):
  frames:      [first, last]
  footage:     {"pattern": "path/f{f:03d}.jpg"} or {"video": "x.mp4", "offset": 0}
  work_size:   [W, H]       tracking resolution
  camera:      {"npz": "...", "key": "C", "tan_half": [0.18, 0.10125]}   (GL row matrices)
  mesh:        {"obj": "...", "part_ids": "...npy"}
  objects:     [{"name": "pose_l", "part": 1, "init": {"npz": "...", "key": "L"},
                 "scale_from_frame": 175, "anchor": 216, "pins": [...]}]
  out:         {"motion": "...json", "review_dir": "...", "video": "...mp4", "review_size": [854,480]}
  export:      {"houdini": {"path": "...json", "pivots": "pose_params.json"}}
"""
import os as _os
# The solver does thousands of small dense solves (6F x 6F). A multi-threaded BLAS makes each one up to ~300x slower
# (thread wake-up per call: 104 ms vs 0.34 ms for 180x180 on a 20-thread CPU), so default it to one thread.
# Must run before NumPy is imported; set OPENBLAS_NUM_THREADS yourself to override. (MKL is left alone: torch uses it.)
_os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
import os
import sys
import json
import time
import argparse
import numpy as np
import cv2

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from motiontrack.frames import FrameSource
from motiontrack.camera import Camera
from motiontrack.mesh import load_obj, MeshObject
from motiontrack.segment import colour_key_mask, iou, backdrop_key_mask
from motiontrack.tracks import klt_tracks, drop_short
from motiontrack.camera import rodrigues, rvec_of
from motiontrack.solve.scene import Scene, Obj
from motiontrack.solve.hypotheses import relative_pose_test
from motiontrack import motion_io, render
from motiontrack.export.houdini import to_houdini_keys
from motiontrack.export.curves import reduce_keys


def T0():
    return time.time()


def log(*a):
    print(*a, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('config')
    ap.add_argument('--stage', default='all')
    ap.add_argument('--no-tracks', action='store_true', help='silhouettes only (debug)')
    args = ap.parse_args()
    cfg_path = os.path.abspath(args.config)
    base = os.path.dirname(cfg_path)
    cfg = json.load(open(cfg_path))
    P = lambda p: p if os.path.isabs(p) else os.path.normpath(os.path.join(base, p))
    cache = P(cfg.get('cache', 'cache'))
    os.makedirs(cache, exist_ok=True)

    f0, f1 = cfg['frames']
    frames = list(range(f0, f1 + 1))
    Fn = len(frames)
    W, H = cfg['work_size']
    t = T0()
    fs = FrameSource(frames, pattern=P(cfg['footage']['pattern']) if 'pattern' in cfg['footage'] else None,
                     video=P(cfg['footage']['video']) if 'video' in cfg['footage'] else None,
                     video_offset=cfg['footage'].get('offset', 0), size=(W, H), cache_dir=cache)
    rgb = fs.load_all()
    gray = [cv2.cvtColor(im, cv2.COLOR_RGB2GRAY) for im in rgb]
    log(f'frames loaded {rgb.shape} in {time.time() - t:.1f}s')

    cc = cfg['camera']
    C = np.load(P(cc['npz']))[cc['key']]
    cam = Camera.from_gl_rows(C, W, H, *cc['tan_half'])
    cam_lo = cam.resized(W // 2, H // 2)

    V, Fc = load_obj(P(cfg['mesh']['obj']))
    pid = np.load(P(cfg['mesh']['part_ids']))
    objs, inits = [], []
    for oc in cfg['objects']:
        fsel = (pid[Fc] == oc['part']).all(1)
        Mi = np.load(P(oc['init']['npz']))[oc['init']['key']]
        # constant scale: the initial guess's scale at a reference frame (gauge choice)
        sref = float(np.cbrt(np.linalg.det(Mi[frames.index(oc.get('scale_from_frame', f0))][:3, :3])))
        if 'scale' in oc:
            sref = float(oc['scale'])
        ob = MeshObject(oc['name'], V, Fc[fsel], scale=sref)
        rv = np.zeros((Fn, 3)); tv = np.zeros((Fn, 3))
        for i in range(Fn):
            r, tt, si = cam.pose_from_world_rows(i, Mi[i])
            rv[i], tv[i] = r, tt * (sref / si)   # same image, constant scale -> depth change
        objs.append(ob); inits.append((rv, tv))
        log(f'object {oc["name"]}: {len(ob.V)} verts, {len(ob.F)} tris, scale {sref:.4f}')

    # ---------------------------------------------------------------- masks
    mpath = os.path.join(cache, 'masks.npy')
    if os.path.exists(mpath) and args.stage not in ('masks',):
        masks = np.load(mpath)
    else:
        t = T0()
        masks = np.zeros((len(objs), Fn, H, W), np.uint8)
        for i in range(Fn):
            kc = dict(cfg.get('key', {}))
            if kc.pop('type', 'colour') == 'backdrop':
                fg = backdrop_key_mask(rgb[i], **kc)
            else:
                fg = colour_key_mask(rgb[i], **kc)
            # pixelwise split: each foreground pixel goes to the nearest predicted object
            dts = []
            for ob, (rv, tv) in zip(objs, inits):
                pm = ob.mask(cam_lo.K[i], rv[i], tv[i], W // 2, H // 2)
                pm = cv2.resize(pm, (W, H), interpolation=cv2.INTER_NEAREST)
                dts.append(cv2.distanceTransform(255 - pm, cv2.DIST_L2, 3))
            lab = np.argmin(np.stack(dts), 0)
            for j in range(len(objs)):
                masks[j, i] = np.where((lab == j) & (fg > 0), 255, 0)
        np.save(mpath, masks)
        log(f'masks in {time.time() - t:.1f}s')
    if args.stage == 'masks':
        return

    # ---------------------------------------------------------------- tracks
    # each provider gives tracks (N,F,2) work px (nan = unseen), conf (N,F), seed (N,) query frame index
    tracks = []
    providers = cfg.get('trackers', [{'type': 'cowtracker'}])
    for j, ob in enumerate(objs):
        trs, cfs, sds = [], [], []
        for pc in providers:
            typ = pc['type']
            tp = os.path.join(cache, f'tracks_{typ}_{ob.name}.npz')
            if os.path.exists(tp) and args.stage not in ('tracks',):
                d = np.load(tp); tr, cf, sd = d['tracks'], d['conf'], d['seed']
            else:
                t = T0()
                opts = {k: v for k, v in pc.items() if k != 'type'}
                qf = [frames.index(f) for f in opts.pop('query_frames', [f0, f1])]
                if typ == 'consensus':
                    # two independent learned trackers follow the SAME query points; keep agreement only
                    from motiontrack.providers.query import query_points
                    from motiontrack.providers.consensus import consensus
                    from motiontrack.providers import cowtracker, alltracker
                    import torch
                    gs, er = opts.pop('grid_step', 6), opts.pop('erode_px', 4)
                    tol, strict = opts.pop('tol', 1.5), opts.pop('strict', True)
                    pts = {q: query_points(masks[j, q], gs, er) for q in qf}
                    outs = {}
                    for name, mod in (('cowtracker', cowtracker), ('alltracker', alltracker)):
                        qtag = '' if list(qf) == [0, 20, 39, 59, 78] else '_q' + '-'.join(map(str, qf))
                        rp = os.path.join(cache, f'tracksraw_{name}_{ob.name}_g{gs}{qtag}.npz')
                        if os.path.exists(rp):
                            d = np.load(rp); outs[name] = (d['tracks'], d['conf'], d['seed'])
                        else:
                            t1 = T0()
                            outs[name] = mod.tracks(rgb, masks[j], qf, points=pts, log=log)
                            np.savez(rp, tracks=outs[name][0], conf=outs[name][1], seed=outs[name][2])
                            log(f'  {name} {ob.name}: {time.time() - t1:.0f}s')
                            cowtracker._MODEL = None; alltracker._model = None
                            torch.cuda.empty_cache()
                    (A, cA, sd), (B, cB, _) = outs['cowtracker'], outs['alltracker']
                    tr, cf, st = consensus(A, cA, B, cB, tol=tol, strict=strict)
                    log(f'  consensus {ob.name}: agree {st["agree"]} of {st["both"]} seen by both '
                        f'({st["disagree"]} disagree, {st["only_a"]}/{st["only_b"]} seen by one)')
                elif typ == 'cowtracker':
                    from motiontrack.providers.cowtracker import tracks as cow_tracks
                    tr, cf, sd = cow_tracks(rgb, masks[j], qf, log=log, **opts)
                elif typ == 'alltracker':
                    from motiontrack.providers.alltracker import tracks as all_tracks
                    tr, cf, sd = all_tracks(rgb, masks[j], qf, log=log, **opts)
                elif typ == 'klt':
                    tr = klt_tracks(gray, list(masks[j]), **opts)
                    cf = np.isfinite(tr[..., 0]).astype(np.float32)
                    sd = np.argmax(np.isfinite(tr[..., 0]), 1)
                else:
                    raise ValueError(typ)
                np.savez(tp, tracks=tr, conf=cf, seed=sd)
                log(f'tracks {typ} {ob.name}: {len(tr)} in {time.time() - t:.1f}s')
            trs.append(tr); cfs.append(cf); sds.append(sd)
        tracks.append((np.concatenate(trs), np.concatenate(cfs), np.concatenate(sds)))
    if args.stage == 'tracks':
        return

    # ---------------------------------------------------------------- solve
    results = {}
    scfg = cfg.get('solve', {})
    sp = os.path.join(cache, 'solve.npz')
    if os.path.exists(sp) and args.stage == 'review':
        d = np.load(sp, allow_pickle=True)
        results = d['results'].item()
        focal_m = float(d['focal'])
    else:
        t = T0()
        sobjs = []
        for j, (ob, oc) in enumerate(zip(objs, cfg['objects'])):
            tr, cf, sd = tracks[j]
            pins = oc.get('pins')
            if pins:
                pins = [dict(p, frame=frames.index(p['frame'])) for p in pins]
            R0 = np.array([rodrigues(r) for r in inits[j][0]])
            sobjs.append(Obj(ob, masks[j], R0, inits[j][1], tr, cf, sd, pins=pins,
                             lattice_dims=tuple(scfg['lattice']) if scfg.get('shape', True) and scfg.get('lattice') else None))
        sc = Scene(sobjs, cam.K, gray=np.stack(gray), focal=scfg.get('focal', False), log=log,
                   **scfg.get('params', {}))
        sc.rgb = rgb                      # colour frames for region-based outline evidence
        anchors = [frames.index(oc.get('anchor', f1)) for oc in cfg['objects']]
        sc.solve(anchors, use_tracks=not args.no_tracks, edges=scfg.get('edges', True),
                 shape=scfg.get('shape', True) and bool(scfg.get('lattice')), **scfg.get('schedule', {}))
        log(f'  solved in {time.time() - t:.1f}s')
        focal_m = sc.m
        for so in sobjs:
            results[so.name] = dict(rv=np.array([rvec_of(R) for R in so.R]), tv=so.t.copy(), stats=sc.stats(so),
                                    lattice=None if so.lat is None else so.lat.D.copy(),
                                    lattice_ctrl=None if so.lat is None else so.lat.ctrl.copy(),
                                    V_deformed=None if so.lat is None else so.mesh.V.copy())
        np.savez(sp, results=np.array(results, dtype=object), focal=focal_m, history=np.array(sc.history))
    # smooth motion: per-frame poses -> robust cubic B-spline (no single-frame stutter)
    if scfg.get('smooth_knots'):
        from motiontrack.solve.smooth import smooth_poses, quality_weights
        for ob in objs:
            r = results[ob.name]
            r['rv_raw'], r['tv_raw'] = r['rv'].copy(), r['tv'].copy()
            r['rv'], r['tv'] = smooth_poses(r['rv'], r['tv'], int(scfg['smooth_knots']),
                                            quality_weights(r['stats']), adaptive=True)
        log(f'motion smoothed: cubic B-spline, knots every {scfg["smooth_knots"]} frames')
    if focal_m != 1.0:
        cam = Camera(cam.K * np.array([[focal_m, 1, 1], [1, focal_m, 1], [1, 1, 1]]), cam.R_wc, cam.t_wc, W, H)
        log(f'focal multiplier {focal_m:.4f}')
    # shape-corrected meshes (for reference; overlays and keys use OUR real mesh)
    for ob in objs:
        Vd = results[ob.name].get('V_deformed')
        if Vd is not None and cfg['out'].get('corrected_mesh_dir'):
            d = P(cfg['out']['corrected_mesh_dir']); os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, f'{ob.name}_corrected.obj'), 'w') as fh:
                fh.write(''.join(f'v {x:.6f} {y:.6f} {z:.6f}\n' for x, y, z in Vd))
                fh.write(''.join(f'f {a + 1} {b + 1} {c + 1}\n' for a, b, c in ob.F))

    # camera-move test: is the relative pose of the objects constant?
    if len(objs) >= 2:
        a, b = objs[0], objs[1]
        ra = dict(R=np.array([rodrigues(r) for r in results[a.name]['rv']]), t=results[a.name]['tv'], s=a.scale)
        rb = dict(R=np.array([rodrigues(r) for r in results[b.name]['rv']]), t=results[b.name]['tv'], s=b.scale)
        hyp = relative_pose_test(cam.K, ra, rb, b.V_rest[::97])
        log(f'camera-move test ({a.name} vs {b.name}): constant relative pose would be off by median '
            f'{hyp["px_median"]:.1f}px, max {hyp["px_max"]:.1f}px; relative rotation drifts up to '
            f'{hyp["rot_drift_max_deg"]:.1f} deg, position {hyp["pos_drift_max_mm"]:.0f} mm')
    else:
        hyp = None

    # ---------------------------------------------------------------- outputs
    out = cfg['out']
    rW, rH = out.get('review_size', [854, 480])
    cam_r = cam.resized(rW, rH)
    objects_doc = {}
    mats_all = {}
    ious = {ob.name: [] for ob in objs}
    rdir = P(out['review_dir'])
    for sub in ('ovl', 'diff'):
        os.makedirs(os.path.join(rdir, sub), exist_ok=True)
    for i, f in enumerate(frames):
        bg = cv2.resize(rgb[i], (rW, rH), interpolation=cv2.INTER_AREA)
        ours, theirs = [], []
        for j, ob in enumerate(objs):
            r = results[ob.name]
            m = ob.mask(cam_r.K[i], r['rv'][i], r['tv'][i], rW, rH)
            th = (cv2.resize(masks[j, i], (rW, rH), interpolation=cv2.INTER_AREA) > 127).astype(np.uint8) * 255
            ious[ob.name].append(iou(m, th))
            ours.append(m); theirs.append(th)
        ov = render.overlay_frame(bg, ours, colours=((255, 25, 35),), thickness=1)
        si = render.silhouette_frame(ours, rW, rH)
        cv2.putText(ov, f'{f}', (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
        both = np.concatenate([ov, si], 1)
        cv2.imwrite(os.path.join(rdir, 'ovl', f'o{f:04d}.png'), both[:, :, ::-1])
        u_o = np.maximum.reduce(ours); u_t = np.maximum.reduce(theirs)
        cv2.imwrite(os.path.join(rdir, 'diff', f'd{f:04d}.png'), render.diff_frame(bg, u_o, u_t)[:, :, ::-1])
    if out.get('video'):
        render.encode(os.path.join(rdir, 'ovl'), 'o%04d.png', P(out['video']), fps=cfg.get('fps', 24))
        log('video', P(out['video']))

    for j, ob in enumerate(objs):
        r = results[ob.name]
        mats = np.array([cam.world_rows(i, r['rv'][i], r['tv'][i], ob.scale) for i in range(Fn)])
        mats_all[ob.name] = mats
        st = r['stats']
        objects_doc[ob.name] = dict(model='rigid3d', scale=ob.scale, world_rows=mats.reshape(Fn, 16),
                                    quality=dict(iou=ious[ob.name],
                                                 track_err_px_median=[x.get('trk_med') for x in st],
                                                 n_tracks=[x.get('trk_n') for x in st],
                                                 silhouette_err_px_median=[x.get('sil_med') for x in st],
                                                 crease_err_px_median=[x.get('edge_med') for x in st],
                                                 px_units=f'{W}x{H}'))
    motion_io.save(P(out['motion']), frames, cfg.get('fps', 24), objects_doc,
                   camera=dict(W=W, H=H, K=cam.K[0], R_wc=cam.R_wc[0], t_wc=cam.t_wc[0]))
    # P13: the same motion as a MotionK spec document (next to the motion file unless out.spec names one)
    from motiontrack import spec as _spec
    from motiontrack.spec.rigid import from_motion_io as _from_mio
    _sp = P(out['spec']) if out.get('spec') else os.path.splitext(P(out['motion']))[0] + '.motionk.json'
    _spec.save(_from_mio(motion_io.load(P(out['motion']))), _sp)
    print('spec  ->', _sp)
    log('motion', P(out['motion']))

    ex = cfg.get('export', {}).get('houdini')
    if ex:
        piv = json.load(open(P(ex['pivots'])))
        keys = {}
        for ob in objs:
            pv = np.c_[piv[ob.name]['px'], piv[ob.name]['py'], piv[ob.name]['pz']]
            keys[ob.name] = to_houdini_keys(mats_all[ob.name], pv)
            keys[ob.name]['frames'] = frames
            # reduced bezier keys per channel (value + slope per key; slope in units per frame)
            tol = ex.get('reduce_tol', {'t': 0.0002, 'r': 0.02})
            red = {}
            for ch in ('tx', 'ty', 'tz', 'rx', 'ry', 'rz'):
                if ch in keys[ob.name]:
                    red[ch] = reduce_keys(frames, keys[ob.name][ch], tol['t'] if ch[0] == 't' else tol['r'])
            keys[ob.name]['reduced'] = red
        json.dump(keys, open(P(ex['path']), 'w'), indent=1)
        log('houdini keys', P(ex['path']))

    hc = cfg.get('export', {}).get('houdini_camera')
    if hc and len(objs) >= 2:
        from motiontrack.export.houdini_camera import camera_move
        from motiontrack.export.houdini import params_from_rows
        ref = frames.index(hc.get('ref_frame', f0))
        rows, statics = camera_move(cam, {ob.name: (results[ob.name]['rv'], results[ob.name]['tv'], ob.scale)
                                          for ob in objs}, ref)
        ck = to_houdini_keys(rows, np.zeros(3)); ck['frames'] = frames
        ck['world_rows'] = rows.reshape(len(frames), 16).tolist()
        piv = json.load(open(P(cfg['export']['houdini']['pivots']))) if cfg['export'].get('houdini') else {}
        st = {}
        for ob in objs:
            pv = np.array([piv[ob.name]['px'][ref], piv[ob.name]['py'][ref], piv[ob.name]['pz'][ref]]) if ob.name in piv else np.zeros(3)
            st[ob.name] = dict(params_from_rows(statics[ob.name], pv), px=float(pv[0]), py=float(pv[1]), pz=float(pv[2]),
                               world_rows=statics[ob.name].ravel().tolist())
        json.dump(dict(note='Camera-move version: objects static at their ref-frame pose, camera animated. '
                            'Same images as the object keys when the camera-move test passes.',
                       ref_frame=frames[ref], camera=ck, objects_static=st, camera_move_test=hyp,
                       focal_multiplier=focal_m), open(P(hc['path']), 'w'), indent=1)
        log('houdini camera-move keys', P(hc['path']))

    summary = {}
    for ob in objs:
        st = results[ob.name]['stats']
        tm = [x['trk_med'] for x in st if x.get('trk_med') is not None]
        sm = [x['sil_med'] for x in st if x.get('sil_med') is not None]
        em = [x['edge_med'] for x in st if x.get('edge_med') is not None]
        summary[ob.name] = dict(iou_mean=float(np.mean(ious[ob.name])), iou_min=float(np.min(ious[ob.name])),
                                track_px_median=float(np.median(tm)) if tm else None,
                                sil_px_median=float(np.median(sm)) if sm else None,
                                crease_px_median=float(np.median(em)) if em else None)
        log(f'{ob.name}: IoU mean {np.mean(ious[ob.name]):.3f} min {np.min(ious[ob.name]):.3f}  '
            f'track px median {summary[ob.name]["track_px_median"]}  silhouette px median {summary[ob.name]["sil_px_median"]}')
    json.dump(dict(summary=summary, per_frame={ob.name: dict(frames=frames, iou=ious[ob.name],
              track_px=[x.get('trk_med') for x in results[ob.name]['stats']],
              sil_px=[x.get('sil_med') for x in results[ob.name]['stats']],
              crease_px=[x.get('edge_med') for x in results[ob.name]['stats']]) for ob in objs},
              focal_multiplier=focal_m, camera_move_test=hyp),
              open(os.path.join(rdir, 'metrics.json'), 'w'), indent=1)

    # shape differences: outline gaps that keep their sign over many frames
    from motiontrack.validate.shape_diff import shape_differences, describe
    sd = shape_differences(cam, objs, results, masks, frames)
    lines = describe(sd)
    json.dump(dict(regions=sd, text=lines), open(os.path.join(rdir, 'shape_differences.json'), 'w'), indent=1)
    open(os.path.join(rdir, 'shape_differences.txt'), 'w', encoding='utf-8').write('\n'.join(lines) + '\n')
    log('shape differences:'); [log('  ' + x) for x in lines[:12]]

    # close-up check sheets (4x) for eye review
    chk = out.get('check_frames')
    if chk:
        from motiontrack.validate.checkframes import check_sheets
        ps = check_sheets(cam, objs, results, rgb, frames, chk, os.path.join(rdir, 'check'))
        log(f'check sheets: {len(ps)} images in', os.path.join(rdir, 'check'))


if __name__ == '__main__':
    main()
