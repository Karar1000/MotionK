import sys, numpy as np, cv2
sys.path.insert(0, 'dev')
from harness import build
from motiontrack.camera import rodrigues, rvec_of
from motiontrack.solve.scene import Scene, proj_jac
from motiontrack.model.edges import crease_samples, match_edges, image_gradients
cfg, cam, objs, anchors, gray, frames = build(sys.argv[1], objs_sel=['pose_l'])
ob = objs[0]; W, H = cfg['work_size']
gt = np.load('cache/synth/gt_pose_l.npy')
for fr in (150, 180, 210):
    f = frames.index(fr)
    r, t, s = cam.pose_from_world_rows(f, gt[f])
    Xr, d2 = crease_samples(ob.mesh, cam.K[f], r, t, W, H)
    Xc = s * Xr @ rodrigues(r).T + t
    uv, _ = proj_jac(cam.K[f], Xc)
    gx, gy = image_gradients(gray[f])
    c, ok = match_edges(uv, d2, gx, gy, search=6, min_mag=4.0)
    e = np.abs(((c - uv) * d2).sum(1))[ok]
    print(fr, 'crease samples', len(Xr), 'matched', ok.sum(), 'err at GT med %.2f p90 %.2f' % (np.median(e), np.percentile(e, 90)) if ok.any() else '')
    if fr == 180:
        img = cv2.cvtColor(gray[f], cv2.COLOR_GRAY2BGR)
        for (x, y), k in zip(uv.astype(int), ok):
            cv2.circle(img, (x, y), 2, (0, 255, 0) if k else (0, 0, 255), -1)
        cv2.imwrite('dev/_edges_gt_180.jpg', cv2.resize(img, (1280, 720)))
