"""Make a test shot for camera tracking (P21): a known camera path (move + handheld shake) through a
textured room, rendered by Blender (Cycles on the GPU). The truth is written next to the frames.

    python -m motiontrack.validate.camera_shot OUT_DIR [--move dolly_pan|tripod_pan|orbit]
        [--frames 96] [--fps 24] [--width 1280] [--height 720] [--fov 50] [--shake 1.0]
        [--k1 -0.1] [--k2 0.0] [--samples 32] [--device gpu|cpu] [--motion-blur] [--shutter 0.5] [--rolling 0.0] [--only 0,48,95] [--seed 0]

OUT_DIR gets f_0000.png..., truth.npz (OpenCV R_wc, t_wc in a Y-up world, metres; K; fps; the shake
that was added; the lens's k1, k2) and blender_camera.json (the camera Blender used, read back).
Blender has no radial lens distortion, so for a bent lens it renders a larger perfect-lens picture at the
same focal length and the frames are bent from that. Blender is found through MOTIONK_BLENDER, PATH, or the usual install folders. Footage stays out of the repo."""
import argparse
import glob
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile

import cv2
import numpy as np

from ..camtrack import synth
from ..camtrack.lens import Lens
from ..camtrack.shake import from_opencv

_C = np.array([[1.0, 0, 0], [0, 0, -1.0], [0, 1.0, 0]])     # MotionK Y-up world -> Blender Z-up


def find_blender():
    for p in [os.environ.get('MOTIONK_BLENDER'), shutil.which('blender')] + sorted(
            glob.glob(r'C:\Program Files\Blender Foundation\Blender *\blender.exe'), reverse=True) + [
            '/Applications/Blender.app/Contents/MacOS/Blender', '/usr/bin/blender']:
        if p and os.path.isfile(p):
            return p
    return None


def make(out_dir, move='dolly_pan', frames=96, fps=24.0, W=1280, H=720, fov_deg=50.0, shake=1.0, samples=32,
         motion_blur=False, shutter=0.5, rolling=0.0, only=None, seed=0, blender=None, device='gpu', log=print,
         k1=0.0, k2=0.0):
    if rolling and (k1 or k2):
        raise ValueError('rolling shutter with a bent lens is not supported: the rows would bend too')
    out_dir = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    path = synth.camera_path(frames, fps, move, shake=shake > 0, shake_scale=shake, seed=seed)
    Rcw, c = from_opencv(path['R_wc'], path['t_wc'])           # GL camera -> world, Y-up
    cams = []
    for R, cc in zip(Rcw, c):
        M = np.eye(4)
        M[:3, :3] = _C @ R
        M[:3, 3] = _C @ cc
        cams.append(M.tolist())
    sensor = 36.0
    f_px = W / (2 * math.tan(math.radians(fov_deg) / 2))
    lens = Lens(f_px, W, H, k1, k2)
    np.savez(os.path.join(out_dir, 'truth.npz'), R_wc=path['R_wc'], t_wc=path['t_wc'], K=lens.K, fps=fps, W=W, H=H,
             k1=k1, k2=k2,
             shake_rot_deg=path['shake_rot_deg'], shake_pos_mm=path['shake_pos_mm'], eye=path['eye'],
             target=path['target'], move=move, motion_blur=motion_blur, rolling=rolling)
    params = dict(fps=fps, sensor_mm=sensor, cam=cams, samples=samples, motion_blur=motion_blur, shutter=shutter,
                  rolling=rolling, only=only, device=device.upper(), cpu_threads=4)
    if lens.perfect:
        _render(dict(params, W=W, H=H, lens_mm=f_px * sensor / W, out_dir=out_dir), blender, log)
    else:
        _render_bent(lens, dict(params, sensor=sensor), out_dir, blender, log)
    return out_dir


def _render(params, blender, log):
    exe = blender or find_blender()
    if exe is None:
        raise RuntimeError('Blender not found: set MOTIONK_BLENDER')
    out_dir = params['out_dir']
    pj = os.path.join(out_dir, 'params.json')
    with open(pj, 'w') as fh:
        json.dump(params, fh)
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'blender_camera_shot.py')
    cmd = [exe, '-b', '--factory-startup', '--python-exit-code', '1', '--python', script, '--', pj]
    log(f'rendering {len(params["only"] or params["cam"])} frame(s) at {params["W"]}x{params["H"]} with Cycles '
        f'({params["device"]}) ...')
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0 or 'DONE' not in p.stdout:
        raise RuntimeError('Blender failed:\n' + (p.stdout[-3000:] + p.stderr[-3000:]))
    # the camera Blender used must be the one we asked for
    with open(os.path.join(out_dir, 'blender_camera.json')) as fh:
        used = np.array(json.load(fh)['cam'])
    err = float(np.abs(used - np.array(params['cam'])).max())
    if err > 1e-5:
        raise RuntimeError(f'Blender keyed a different camera (max matrix diff {err:.2e})')
    log(f'done: {out_dir} (camera read back from Blender matches within {err:.1e})')


def _render_bent(lens, params, out_dir, blender, log):
    """Render what a perfect lens of the same focal length sees, large enough to cover the bent picture,
    then sample each frame through the lens."""
    W, H = lens.W, lens.H
    g = np.stack(np.meshgrid(np.arange(W), np.arange(H)), -1).astype(float)
    flat = lens.undistort(g)
    if np.linalg.norm((flat - lens.centre) / lens.f, axis=-1).max() >= 0.999 * lens.r_max():
        raise ValueError('this distortion folds the picture inside the frame: use a smaller |k1| or field of view')
    half = np.abs(flat - lens.centre).reshape(-1, 2).max(0)
    W2, H2 = (int(2 * math.ceil(v + 4)) for v in half)                    # 4 px margin for the resampling
    at = (flat - lens.centre + [W2 / 2 - 0.5, H2 / 2 - 0.5]).astype(np.float32)
    sensor = params.pop('sensor')
    with tempfile.TemporaryDirectory(dir=out_dir) as tmp:
        _render(dict(params, W=W2, H=H2, lens_mm=lens.f * sensor / W2, out_dir=tmp), blender, log)
        for fn in sorted(glob.glob(os.path.join(tmp, 'f_*.png'))):
            cv2.imwrite(os.path.join(out_dir, os.path.basename(fn)),
                        cv2.remap(cv2.imread(fn), at[..., 0], at[..., 1], cv2.INTER_LANCZOS4))
        for fn in ('params.json', 'blender_camera.json'):
            shutil.copy(os.path.join(tmp, fn), out_dir)
    log(f'bent through k1={lens.k1:+.3f}, k2={lens.k2:+.3f}: {out_dir}')


def load_truth(out_dir):
    """truth.npz as a dict, with the lens: what camtrack.synth.compare wants."""
    with np.load(os.path.join(out_dir, 'truth.npz')) as z:
        t = {k: z[k] for k in z.files}
    t['W'], t['H'] = int(t['W']), int(t['H'])
    t['lens'] = Lens(float(t['K'][0, 0]), t['W'], t['H'], float(t.get('k1', 0.0)), float(t.get('k2', 0.0)))
    return t


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    a.add_argument('out_dir')
    a.add_argument('--move', default='dolly_pan', choices=['dolly_pan', 'tripod_pan', 'orbit'])
    a.add_argument('--frames', type=int, default=96)
    a.add_argument('--fps', type=float, default=24.0)
    a.add_argument('--width', type=int, default=1280)
    a.add_argument('--height', type=int, default=720)
    a.add_argument('--fov', type=float, default=50.0)
    a.add_argument('--k1', type=float, default=0.0)
    a.add_argument('--k2', type=float, default=0.0)
    a.add_argument('--shake', type=float, default=1.0)
    a.add_argument('--samples', type=int, default=32)
    a.add_argument('--device', default='gpu', choices=['gpu', 'cpu'])
    a.add_argument('--motion-blur', action='store_true')
    a.add_argument('--shutter', type=float, default=0.5)
    a.add_argument('--rolling', type=float, default=0.0)
    a.add_argument('--only', default=None, help='comma-separated frame indices to render')
    a.add_argument('--seed', type=int, default=0)
    o = a.parse_args(argv)
    only = [int(v) for v in o.only.split(',')] if o.only else None
    make(o.out_dir, o.move, o.frames, o.fps, o.width, o.height, o.fov, o.shake, o.samples, o.motion_blur,
         o.shutter, o.rolling, only, o.seed, device=o.device, k1=o.k1, k2=o.k2)


if __name__ == '__main__':
    sys.exit(main())
