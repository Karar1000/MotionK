"""Tests for MotionK spec v1 exporters: glTF 2.0, USD ASCII (.usda), and Lottie JSON (P14)."""
import base64
import json
import os
import subprocess
import sys

import numpy as np

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from motiontrack import spec
from motiontrack.export.gltf import export_gltf, to_gltf
from motiontrack.export.lottie import export_lottie, to_lottie
from motiontrack.export.usd import export_usd, to_usda
from motiontrack.spec import rigid, web as spec_web

SPEC_ASSETS = os.path.join(ROOT, 'tests', 'assets', 'spec')


def _make_3d_motion_doc():
    """Synthetic 3D rigid motion + camera spec document."""
    n = 10
    frames = np.arange(10, 10 + n, dtype=np.float64)
    rows = []
    for i in range(n):
        ang = 0.05 * i
        c, s = np.cos(ang), np.sin(ang)
        R = np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])
        M = np.eye(4)
        M[:3, :3] = (1.1 * R).T
        M[3, :3] = [0.02 * i, 0.1, -0.5]
        rows.append(M.reshape(-1))
    mt = {
        'frames': frames.tolist(),
        'fps': 24.0,
        'objects': {'hero': {'world_rows': rows, 'model': 'rigid3d'}},
        'camera': {
            'W': 1920, 'H': 1080,
            'K': [[1200.0, 0.0, 960.0], [0.0, 1200.0, 540.0], [0.0, 0.0, 1.0]],
            'R_wc': np.eye(3).tolist(),
            't_wc': [0.0, 0.0, 2.0],
        },
    }
    doc = rigid.from_motion_io(mt)
    assert spec.validate(doc) == []
    return doc


def _read_accessor(gltf, raw_bin, acc_idx):
    acc = gltf['accessors'][acc_idx]
    bv = gltf['bufferViews'][acc['bufferView']]
    width = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4}[acc['type']]
    offset = bv.get('byteOffset', 0)
    data = np.frombuffer(raw_bin, dtype='<f4', count=acc['count'] * width, offset=offset)
    return data.reshape(acc['count'], width) if width > 1 else data


def test_gltf_export_roundtrip_and_example(tmp_path):
    doc = _make_3d_motion_doc()
    gltf_path = tmp_path / 'scene.gltf'
    export_gltf(doc, str(gltf_path), embed_buffer=True)

    gltf = json.loads(gltf_path.read_text(encoding='utf-8'))
    assert gltf['asset']['version'] == '2.0'
    assert len(gltf['nodes']) == 2
    assert len(gltf['cameras']) == 1
    assert len(gltf['animations']) == 1

    # Decode embedded base64 buffer and verify exact translation & quaternion values
    uri = gltf['buffers'][0]['uri']
    assert uri.startswith('data:application/octet-stream;base64,')
    raw_bin = base64.b64decode(uri.split(',', 1)[1])

    anim = gltf['animations'][0]
    by_path = {ch['target']['path']: ch['sampler'] for ch in anim['channels']}
    assert {'translation', 'rotation', 'scale'} <= set(by_path.keys())

    t_vals = _read_accessor(gltf, raw_bin, anim['samplers'][by_path['translation']]['input'])
    tr_vals = _read_accessor(gltf, raw_bin, anim['samplers'][by_path['translation']]['output'])
    q_vals = _read_accessor(gltf, raw_bin, anim['samplers'][by_path['rotation']]['output'])
    assert len(t_vals) == 10
    assert abs(float(t_vals[-1]) - 9.0 / 24.0) < 1e-5
    assert np.allclose(tr_vals[-1], [0.18, 0.1, -0.5], atol=1e-5)
    assert np.allclose(np.linalg.norm(q_vals, axis=1), 1.0, atol=1e-5)

    # Also test sidecar .bin export on the committed example spec
    ex = spec.load(os.path.join(SPEC_ASSETS, 'object_and_camera_3d.motionk.json'))
    sidecar_path = tmp_path / 'ex.gltf'
    export_gltf(ex, str(sidecar_path), embed_buffer=False)
    assert sidecar_path.is_file()
    ex_gltf = json.loads(sidecar_path.read_text(encoding='utf-8'))
    assert ex_gltf['asset']['version'] == '2.0'


def test_usd_export_structure_and_values(tmp_path):
    doc = _make_3d_motion_doc()
    usda_path = tmp_path / 'scene.usda'
    export_usd(doc, str(usda_path))
    txt = usda_path.read_text(encoding='utf-8')

    assert txt.startswith('#usda 1.0')
    assert 'upAxis = "Y"' in txt
    assert 'timeCodesPerSecond = 24' in txt
    assert 'def Xform "hero"' in txt
    assert 'def Camera "camera"' in txt
    assert 'double3 xformOp:translate.timeSamples' in txt
    assert 'quatf xformOp:orient.timeSamples' in txt
    assert 'float3 xformOp:scale.timeSamples' in txt
    assert 'focalLength =' in txt
    assert 'horizontalAperture = 0.36' in txt                    # 36 mm in tenths of a metre

    # Also smoke-test committed 3D example
    ex = spec.load(os.path.join(SPEC_ASSETS, 'object_and_camera_3d.motionk.json'))
    ex_txt = to_usda(ex)
    assert ex_txt.startswith('#usda 1.0')


def test_lottie_export_structure_and_keyframes(tmp_path):
    ex_path = os.path.join(SPEC_ASSETS, 'web_reveal_stagger.motionk.json')
    doc = spec.load(ex_path)
    out = tmp_path / 'anim.lottie.json'
    export_lottie(doc, str(out))

    lt = json.loads(out.read_text(encoding='utf-8'))
    assert lt['v'] == '5.7.4'
    assert lt['fr'] > 0
    assert lt['w'] > 0 and lt['h'] > 0
    assert len(lt['layers']) >= 1
    for layer in lt['layers']:
        assert layer['ty'] == 4
        assert set(layer['ks'].keys()) >= {'o', 'r', 'p', 's'}


def test_spec_cli_export(tmp_path):
    src = os.path.join(SPEC_ASSETS, 'object_and_camera_3d.motionk.json')
    for dst_name in ('out.gltf', 'out.usda'):
        dst = tmp_path / dst_name
        res = subprocess.run(
            [sys.executable, '-m', 'motiontrack.spec', 'export', src, str(dst)],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0, res.stderr or res.stdout
        assert dst.is_file() and dst.stat().st_size > 0

    web_src = os.path.join(SPEC_ASSETS, 'web_reveal_stagger.motionk.json')
    lottie_dst = tmp_path / 'out.json'
    res = subprocess.run(
        [sys.executable, '-m', 'motiontrack.spec', 'export', web_src, str(lottie_dst)],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr or res.stdout
    assert json.loads(lottie_dst.read_text(encoding='utf-8'))['v'] == '5.7.4'
