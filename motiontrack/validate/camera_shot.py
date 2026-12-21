"""Make a test shot for camera tracking (P21): a known camera path (move + handheld shake) through a
textured room, rendered by Blender (Cycles on the GPU). The truth is written next to the frames.

    python -m motiontrack.validate.camera_shot OUT_DIR [--move dolly_pan|tripod_pan|orbit]
        [--frames 96] [--fps 24] [--width 1280] [--height 720] [--fov 50] [--shake 1.0]
        [--samples 32] [--device gpu|cpu] [--motion-blur] [--shutter 0.5] [--rolling 0.0] [--only 0,48,95] [--seed 0]

OUT_DIR gets f_0000.png..., truth.npz (OpenCV R_wc, t_wc in a Y-up world, metres; K; fps; the shake
that was added) and blender_camera.json (the camera Blender used, read back). Blender is found
through MOTIONK_BLENDER, PATH, or the usual install folders. Footage stays out of the repo."""
import argparse
import glob
import json
import math
import os
import shutil
import subprocess
import sys

import numpy as np

from ..camtrack import synth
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
         motion_blur=False, shutter=0.5, rolling=0.0, only=None, seed=0, blender=None, device='gpu', log=print):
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
    params = dict(W=W, H=H, fps=fps, lens_mm=f_px * sensor / W, sensor_mm=sensor, cam=cams, samples=samples,
                  motion_blur=motion_blur, shutter=shutter, rolling=rolling, out_dir=out_dir, only=only,
                  device=device.upper(), cpu_threads=4)
    pj = os.path.join(out_dir, 'params.json')
    json.dump(params, open(pj, 'w'))
    K = np.array([[f_px, 0, W / 2 - 0.5], [0, f_px, H / 2 - 0.5], [0, 0, 1.0]])
    np.savez(os.path.join(out_dir, 'truth.npz'), R_wc=path['R_wc'], t_wc=path['t_wc'], K=K, fps=fps, W=W, H=H,
             shake_rot_deg=path['shake_rot_deg'], shake_pos_mm=path['shake_pos_mm'], eye=path['eye'],
             target=path['target'], move=move, motion_blur=motion_blur, rolling=rolling)
    exe = blender or find_blender()
    if exe is None:
        raise RuntimeError('Blender not found: set MOTIONK_BLENDER')
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'blender_camera_shot.py')
    env = dict(os.environ)
    cmd = [exe, '-b', '--factory-startup', '--python-exit-code', '1', '--python', script, '--', pj]
    log(f'rendering {len(only) if only else frames} frame(s) of {move} at {W}x{H} with Cycles ({device.upper()}) ...')
    p = subprocess.run(cmd, env=env, capture_output=True, text=True)
    if p.returncode != 0 or 'DONE' not in p.stdout:
        raise RuntimeError('Blender failed:\n' + (p.stdout[-3000:] + p.stderr[-3000:]))
    # the camera Blender used must be the one we asked for
    used = np.array(json.load(open(os.path.join(out_dir, 'blender_camera.json')))['cam'])
    err = float(np.abs(used - np.array(cams)).max())
    if err > 1e-5:
        raise RuntimeError(f'Blender keyed a different camera (max matrix diff {err:.2e})')
    log(f'done: {out_dir} (camera read back from Blender matches within {err:.1e})')
    return out_dir


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    a.add_argument('out_dir')
    a.add_argument('--move', default='dolly_pan', choices=['dolly_pan', 'tripod_pan', 'orbit'])
    a.add_argument('--frames', type=int, default=96)
    a.add_argument('--fps', type=float, default=24.0)
    a.add_argument('--width', type=int, default=1280)
    a.add_argument('--height', type=int, default=720)
    a.add_argument('--fov', type=float, default=50.0)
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
         o.shutter, o.rolling, only, o.seed, device=o.device)


if __name__ == '__main__':
    sys.exit(main())
