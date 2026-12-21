"""Tests for P19 universal check loop (motiontrack.spec.verify + CLI)."""
import copy
import json
import os
import subprocess
import sys

import cv2
import numpy as np

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from motiontrack import spec
from motiontrack.spec import rigid
from motiontrack.spec.verify import (
    available_targets,
    diff_specs_per_frame,
    verify_bundle_pair,
    verify_export_roundtrip,
    verify_target,
)

SPEC_ASSETS = os.path.join(ROOT, 'tests', 'assets', 'spec')


def _make_3d_doc():
    n = 12
    frames = np.arange(0, n, dtype=np.float64)
    rows = []
    for i in range(n):
        ang = 0.08 * i
        c, s = np.cos(ang), np.sin(ang)
        R = np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])
        M = np.eye(4)
        M[:3, :3] = (1.25 * R).T
        M[3, :3] = [0.03 * i, -0.05 + 0.01 * i, -0.8]
        rows.append(M.reshape(-1))
    mt = {
        'frames': frames.tolist(),
        'fps': 24.0,
        'objects': {'cube': {'world_rows': rows, 'model': 'rigid3d'}},
        'camera': {
            'W': 1920, 'H': 1080,
            'K': [[1200.0, 0.0, 960.0], [0.0, 1200.0, 540.0], [0.0, 0.0, 1.0]],
            'R_wc': np.eye(3).tolist(),
            't_wc': [0.0, 0.0, 2.5],
        },
    }
    return rigid.from_motion_io(mt)


def _write_minimal_bundle(bundle_dir, shift_px=0.0):
    frames_dir = os.path.join(bundle_dir, 'frames')
    os.makedirs(frames_dir, exist_ok=True)
    n = 4
    manifest = {'version': 1, 'clock': {'fps': 24, 'frame_count': n}}
    with open(os.path.join(bundle_dir, 'manifest.json'), 'w', encoding='utf-8') as fh:
        json.dump(manifest, fh)
    hints_lines = []
    for i in range(n):
        img = np.zeros((32, 32, 3), dtype=np.uint8)
        x0 = min(20, int(round(4 + i * 2 + shift_px)))
        img[8:16, x0:x0 + 6] = 255
        cv2.imwrite(os.path.join(frames_dir, f'{i:06d}.png'), img)
        hints_lines.append(json.dumps({
            'frame': i,
            'elements': [{'id': 'hero', 'rect': [float(4 + i * 2 + shift_px), 8.0, 6.0, 8.0], 'opacity': 1.0}],
        }))
    with open(os.path.join(bundle_dir, 'hints.jsonl'), 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(hints_lines) + '\n')


def test_diff_specs_per_frame_exact_and_perturbed():
    ref = _make_3d_doc()
    same = diff_specs_per_frame(ref, ref, tol=1e-6)
    assert same['status'] == 'pass'
    assert same['passed'] is True
    assert same['summary']['failed_channels'] == 0
    assert same['summary']['max_err'] == 0.0
    assert 'cube' in same['per_element']

    perturbed = copy.deepcopy(ref)
    ch = rigid.channel(perturbed, 'cube.translation')
    # Perturb frame 5 X coordinate by 0.05
    vals = ch['samples']['v']
    vals[5 * 3] = float(vals[5 * 3]) + 0.05
    res = diff_specs_per_frame(ref, perturbed, tol=1e-3)
    assert res['status'] == 'fail'
    assert res['passed'] is False
    assert res['per_channel']['cube.translation']['max_err_frame'] == 5
    assert abs(res['per_channel']['cube.translation']['max_err'] - 0.05) < 1e-6
    assert res['per_element']['cube']['pass'] is False


def test_verify_export_roundtrip_3d_and_2d():
    doc3d = _make_3d_doc()
    r_gltf = verify_export_roundtrip(doc3d, 'gltf', tol=1e-4, quat_deg_tol=0.05)
    assert r_gltf['status'] == 'pass', r_gltf
    assert r_gltf['target'] == 'gltf'
    assert r_gltf['per_channel']['cube.rotation']['max_angle_deg'] < 0.05

    r_usd = verify_export_roundtrip(doc3d, 'usd', tol=1e-3, quat_deg_tol=0.05)
    assert r_usd['status'] == 'pass', r_usd
    assert r_usd['target'] == 'usd'

    doc2d = spec.load(os.path.join(SPEC_ASSETS, 'web_reveal_stagger.motionk.json'))
    r_lottie = verify_export_roundtrip(doc2d, 'lottie', tol=0.5)
    assert r_lottie['target'] == 'lottie'
    assert r_lottie['exported_entities'] >= 1


def test_verify_bundle_pair_and_runtime_skip(tmp_path):
    ref_b = str(tmp_path / 'ref')
    same_b = str(tmp_path / 'same')
    bad_b = str(tmp_path / 'bad')
    _write_minimal_bundle(ref_b, shift_px=0.0)
    _write_minimal_bundle(same_b, shift_px=0.0)
    _write_minimal_bundle(bad_b, shift_px=3.0)

    ok = verify_bundle_pair(ref_b, same_b, px_tol=0.5)
    assert ok['status'] == 'pass'
    assert ok['per_element']['hero']['rect_err_max_px'] == 0.0

    bad = verify_bundle_pair(ref_b, bad_b, px_tol=0.5)
    assert bad['status'] == 'fail'
    assert bad['per_element']['hero']['rect_err_max_px'] == 3.0

    avail = available_targets()
    assert avail['gltf']['available'] is True
    assert avail['usd']['available'] is True
    assert avail['lottie']['available'] is True
    assert avail['bundle']['available'] is True

    ext = verify_target('blender', ref_b)
    assert ext['status'] == 'skipped'
    assert ext['passed'] is None


def test_verify_cli_json(tmp_path):
    doc = _make_3d_doc()
    src = str(tmp_path / 'src.motionk.json')
    spec.save(doc, src)

    res = subprocess.run(
        [sys.executable, '-m', 'motiontrack.spec', 'verify', src, '--target', 'gltf', '--json'],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr or res.stdout
    report = json.loads(res.stdout)
    assert report['status'] == 'pass'
    assert report['target'] == 'gltf'
    assert 'cube' in report['per_element']
