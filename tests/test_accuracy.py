"""Accuracy and smoke tests on the self-contained procedural 3D test scene (P4).

Run everything (full accuracy test skips automatically if CUDA/trackers are unavailable):
    pytest tests/test_accuracy.py -v

Run the full accuracy pipeline explicitly on a CUDA machine:
    MOTIONK_REQUIRE_CUDA=1 pytest tests/test_accuracy.py -v -k test_procedural_accuracy
"""
import json
import os
import subprocess
import sys

import cv2
import numpy as np
import pytest
import trimesh

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from motiontrack.mesh import load_obj
from motiontrack.segment import backdrop_key_mask
from motiontrack.validate import synth

CFG_PATH = os.path.join(ROOT, 'configs', 'synth_procedural.json')
OBJ_PATH = os.path.join(ROOT, 'tests', 'assets', 'procedural_bar.obj')


def _cuda_and_trackers_ready():
    """Return (ready: bool, reason: str) for the full learned-tracker pipeline."""
    try:
        import torch
    except ImportError:
        return False, 'PyTorch is not installed'
    if not torch.cuda.is_available():
        return False, 'CUDA GPU is not available'
    tp = os.path.join(ROOT, 'third_party')
    required = [
        os.path.join(tp, 'cowtracker-main'),
        os.path.join(tp, 'alltracker-master'),
        os.path.join(tp, 'weights', 'cowtracker_model.pth'),
        os.path.join(tp, 'weights', 'alltracker.pth'),
    ]
    missing = [os.path.relpath(p, ROOT) for p in required if not os.path.exists(p)]
    if missing:
        return False, f'Missing third_party assets: {", ".join(missing)}'
    return True, ''


def test_procedural_mesh_geometry():
    """Verify the procedural bar OBJ is watertight with flat faces, sharp creases, and a curved end."""
    assert os.path.isfile(OBJ_PATH), f'Missing procedural mesh: {OBJ_PATH}'
    V, F = load_obj(OBJ_PATH, cache=False)
    assert len(V) >= 500
    assert len(F) >= 1000

    tm = trimesh.Trimesh(vertices=V, faces=F, process=False)
    assert tm.is_watertight, 'Procedural mesh must be watertight'

    # Check that the mesh has both flat/smooth transitions (small dihedral angles) and sharp creases (> 30 deg)
    angles_deg = np.degrees(tm.face_adjacency_angles)
    assert (angles_deg < 2.0).sum() > 200, 'Expected flat faces'
    assert (angles_deg > 30.0).sum() > 50, 'Expected sharp bevel creases'
    assert ((angles_deg >= 5.0) & (angles_deg <= 25.0)).sum() > 50, 'Expected smooth curved end'


def test_procedural_synth_generation():
    """Generate the 30-frame procedural synthetic shot and verify frames, masks, and bounds."""
    cfg = json.load(open(CFG_PATH))
    out_dir = os.path.normpath(os.path.join(os.path.dirname(CFG_PATH), cfg['synth']['out_dir']))
    run_json = os.path.join(out_dir, 'run.json')

    if not os.path.isfile(run_json):
        synth.make(CFG_PATH)

    assert os.path.isfile(run_json)
    assert os.path.isfile(os.path.join(out_dir, 'guess.npz'))
    assert os.path.isfile(os.path.join(out_dir, 'part_ids.npy'))
    assert os.path.isfile(os.path.join(out_dir, 'gt_bar.npy'))

    f0, f1 = cfg['frames']
    W, H = cfg['work_size']
    key_cfg = {k: v for k, v in cfg['key'].items() if k != 'type'}

    for f in (f0, (f0 + f1) // 2, f1):
        img_path = os.path.join(out_dir, f'f{f:03d}.png')
        assert os.path.isfile(img_path), f'Missing rendered frame {img_path}'
        bgr = cv2.imread(img_path)
        assert bgr is not None and bgr.shape == (H, W, 3)
        rgb = bgr[:, :, ::-1]
        mask = backdrop_key_mask(rgb, **key_cfg)
        area = int((mask > 0).sum())
        assert area > 10000, f'Frame {f} segmented area too small: {area}'
        # Ensure object stays clear of the frame border
        assert mask[0, :].sum() == 0 and mask[-1, :].sum() == 0
        assert mask[:, 0].sum() == 0 and mask[:, -1].sum() == 0


def _ensure_run_json(cfg, out_dir):
    """Ensure synthetic frames exist and sync solve/trackers/key edits from CFG_PATH into run.json."""
    run_json = os.path.join(out_dir, 'run.json')
    if not os.path.isfile(run_json):
        synth.make(CFG_PATH)
        return run_json
    run = json.load(open(run_json))
    for k in ('solve', 'trackers', 'key'):
        if k in cfg:
            run[k] = cfg[k]
    json.dump(run, open(run_json, 'w'), indent=1)
    return run_json


def test_gt_minimum_unbiased():
    """Verify outline and crease signed offsets at the GT pose are each within ±0.1 px (CPU-only, no tracks needed)."""
    dev_dir = os.path.join(ROOT, 'dev')
    if not os.path.isfile(os.path.join(dev_dir, 'cost_at_gt.py')):
        pytest.skip('dev/cost_at_gt.py not present on this branch')
    if dev_dir not in sys.path:
        sys.path.insert(0, dev_dir)

    from cost_at_gt import signed_offsets
    from motiontrack.camera import Camera, rodrigues
    from motiontrack.frames import FrameSource
    from motiontrack.mesh import MeshObject
    from motiontrack.solve.scene import Obj, Scene

    cfg = json.load(open(CFG_PATH))
    out_dir = os.path.normpath(os.path.join(os.path.dirname(CFG_PATH), cfg['synth']['out_dir']))
    run_json = _ensure_run_json(cfg, out_dir)
    run = json.load(open(run_json))

    masks_path = os.path.join(run['cache'], 'masks.npy')
    if not os.path.isfile(masks_path):
        r0 = subprocess.run(
            [sys.executable, os.path.join(ROOT, 'track3d.py'), run_json, '--stage', 'masks'],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        assert r0.returncode == 0, f'masks stage failed: {r0.stderr or r0.stdout}'

    f0, f1 = run['frames']
    frames = list(range(f0, f1 + 1))
    W, H = run['work_size']
    fs = FrameSource(frames, pattern=run['footage']['pattern'], size=(W, H), cache_dir=run['cache'])
    rgb = fs.load_all()
    gray = np.stack([cv2.cvtColor(im, cv2.COLOR_RGB2GRAY) for im in rgb])
    C = np.load(run['camera']['npz'])[run['camera']['key']]
    cam = Camera.from_gl_rows(C, W, H, *run['camera']['tan_half'])
    V, Fc = load_obj(run['mesh']['obj'])
    pid = np.load(run['mesh']['part_ids'])
    masks = np.load(masks_path)

    sobjs = []
    for j, oc in enumerate(run['objects']):
        gt = np.load(os.path.join(out_dir, f'gt_{oc["name"]}.npy'))
        sref = float(np.cbrt(np.linalg.det(gt[0][:3, :3])))
        ob = MeshObject(oc['name'], V, Fc[(pid[Fc] == oc['part']).all(1)], scale=sref)
        P = [cam.pose_from_world_rows(i, gt[i]) for i in range(len(gt))]
        R_gt = np.array([rodrigues(p[0]) for p in P])
        t_gt = np.array([p[1] for p in P])
        sobjs.append(Obj(ob, masks[j], R_gt, t_gt))

    params = run.get('solve', {}).get('params', {})
    sc = Scene(sobjs, cam.K, gray=gray, focal=False, log=lambda *a, **k: None, **params)
    sc.region = False
    sc.edge_search = 4.0

    # Sample evenly across the clip on CPU (or all frames if embreex is available)
    try:
        __import__('embreex')
        eval_frames = list(range(len(frames)))
    except ImportError:
        eval_frames = list(range(0, len(frames), 5))

    for so in sobjs:
        sc.update_sil(so, frames=eval_frames)
        sc.update_edges(so, frames=eval_frames)
        for cue, terms in (('outline', so.sil), ('crease', so.edge)):
            signed, mag, n = signed_offsets(sc, so, terms)
            assert n > 0, f'{so.name} {cue}: no matched samples'
            assert abs(signed) <= 0.1, (
                f'{so.name} {cue} biased at GT pose: signed={signed:+.3f} px (|err|={mag:.3f} px, n={n})'
            )


@pytest.mark.xfail(strict=True, reason='P11 follow-up: ±0.1 px end-crease pattern -> 0.5° tilt+depth')
def test_procedural_accuracy():
    """Run the full MotionK 3D tracker on the 30-frame procedural shot and assert accuracy thresholds."""
    ready, reason = _cuda_and_trackers_ready()
    if not ready:
        if os.environ.get('MOTIONK_REQUIRE_CUDA') == '1':
            pytest.fail(f'Full accuracy test required but environment not ready: {reason}')
        pytest.skip(f'Skipping full CUDA accuracy test: {reason}')

    cfg = json.load(open(CFG_PATH))
    out_dir = os.path.normpath(os.path.join(os.path.dirname(CFG_PATH), cfg['synth']['out_dir']))
    run_json = _ensure_run_json(cfg, out_dir)

    res = subprocess.run(
        [sys.executable, os.path.join(ROOT, 'track3d.py'), run_json],
        cwd=ROOT,
        check=False,
    )
    assert res.returncode == 0, f'track3d.py failed with exit code {res.returncode}'

    report = synth.evaluate(CFG_PATH)
    assert report, 'synth.evaluate returned an empty report'

    for name, metrics in report.items():
        rot_med = metrics['rot'][0]
        pos_med = metrics['pos_mm'][0]
        px_med = metrics['px'][0]
        assert rot_med < 0.3, f'{name}: median rotation error {rot_med:.3f} deg >= 0.3 deg'
        assert pos_med < 1.0, f'{name}: median position error {pos_med:.2f} mm >= 1.0 mm'
        assert px_med < 1.0, f'{name}: median reprojection error {px_med:.2f} px >= 1.0 px'


def test_procedural_accuracy_gt_tracks(tmp_path):
    """Optional CPU/no-tracker verification using ground-truth 2D tracks (set MOTIONK_GT_TRACKS=1)."""
    if os.environ.get('MOTIONK_GT_TRACKS') != '1':
        pytest.skip('Set MOTIONK_GT_TRACKS=1 to run the solver with ground-truth tracks')

    from motiontrack.providers.query import query_points

    cfg = json.load(open(CFG_PATH))
    out_dir = os.path.normpath(os.path.join(os.path.dirname(CFG_PATH), cfg['synth']['out_dir']))
    run_json = _ensure_run_json(cfg, out_dir)

    run = json.load(open(run_json))
    work_cache = str(tmp_path / 'cache')
    os.makedirs(work_cache, exist_ok=True)
    run['cache'] = work_cache
    run['out'] = {
        'motion': str(tmp_path / 'motion.json'),
        'review_dir': str(tmp_path / 'review'),
        'video': str(tmp_path / 'review.mp4'),
        'review_size': [640, 360],
    }
    tmp_run = str(tmp_path / 'run.json')
    json.dump(run, open(tmp_run, 'w'), indent=1)

    # First build masks only
    r0 = subprocess.run([sys.executable, os.path.join(ROOT, 'track3d.py'), tmp_run, '--stage', 'masks'], cwd=ROOT)
    assert r0.returncode == 0
    masks = np.load(os.path.join(work_cache, 'masks.npy'))

    # Populate consensus track cache with exact ground-truth tracks
    f0, f1 = run['frames']
    frames = list(range(f0, f1 + 1))
    qf = [frames.index(f) for f in run['trackers'][0]['query_frames']]
    gs = run['trackers'][0].get('grid_step', 6)
    for j, oc in enumerate(run['objects']):
        pts = {q: query_points(masks[j, q], gs, 4) for q in qf}
        T = synth.gt_tracks(run, out_dir, oc['name'], oc['part'], pts)
        cf = np.isfinite(T[..., 0]).astype(np.float32)
        sd = np.concatenate([np.full(len(pts[q]), q, dtype=np.int64) for q in qf])
        np.savez(os.path.join(work_cache, f'tracks_consensus_{oc["name"]}.npz'), tracks=T, conf=cf, seed=sd)

    r1 = subprocess.run([sys.executable, os.path.join(ROOT, 'track3d.py'), tmp_run], cwd=ROOT)
    assert r1.returncode == 0

    # Evaluate against ground truth in out_dir using tmp_path's motion.json
    orig_motion = json.load(open(run_json))['out']['motion']
    os.makedirs(os.path.dirname(orig_motion), exist_ok=True)
    with open(tmp_path / 'motion.json') as src_f, open(orig_motion, 'w') as dst_f:
        dst_f.write(src_f.read())
    report = synth.evaluate(CFG_PATH)
    for name, metrics in report.items():
        assert metrics['rot'][0] < 0.3
        assert metrics['pos_mm'][0] < 1.0
        assert metrics['px'][0] < 1.0

