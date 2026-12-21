"""Round-trip tests for P15 spec importers: glTF 2.0, USD ASCII (.usda), and Lottie JSON."""
import json
import os
import subprocess
import sys

import numpy as np

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from motiontrack import spec
from motiontrack.export.gltf import export_gltf
from motiontrack.export.lottie import export_lottie
from motiontrack.export.usd import export_usd
from motiontrack.spec import rigid
from motiontrack.spec.importers import from_gltf, from_lottie, from_usda

SPEC_ASSETS = os.path.join(ROOT, 'tests', 'assets', 'spec')


def _make_3d_doc():
    n = 12
    frames = np.arange(5, 5 + n, dtype=np.float64)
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


def test_gltf_export_import_roundtrip(tmp_path):
    orig = _make_3d_doc()
    gltf_p = tmp_path / 'rt.gltf'
    export_gltf(orig, str(gltf_p), embed_buffer=True)

    imp = from_gltf(str(gltf_p), fps=24.0)
    assert spec.validate(imp) == []
    assert set(imp['entities'].keys()) == {'cube', 'camera'}

    tr_orig = spec.arr(rigid.channel(orig, 'cube.translation')['samples']['v']).reshape(-1, 3)
    tr_imp = spec.arr(rigid.channel(imp, 'cube.translation')['samples']['v']).reshape(-1, 3)
    assert np.allclose(tr_orig, tr_imp, atol=1e-5)

    q_orig = spec.arr(rigid.channel(orig, 'cube.rotation')['samples']['v']).reshape(-1, 4)
    q_imp = spec.arr(rigid.channel(imp, 'cube.rotation')['samples']['v']).reshape(-1, 4)
    for a, b in zip(q_orig, q_imp):
        assert min(np.linalg.norm(a - b), np.linalg.norm(a + b)) < 1e-5


def test_usd_export_import_roundtrip(tmp_path):
    orig = _make_3d_doc()
    usda_p = tmp_path / 'rt.usda'
    export_usd(orig, str(usda_p))

    imp = from_usda(str(usda_p))
    assert spec.validate(imp) == []
    assert set(imp['entities'].keys()) == {'cube', 'camera'}

    tr_orig = spec.arr(rigid.channel(orig, 'cube.translation')['samples']['v']).reshape(-1, 3)
    tr_imp = spec.arr(rigid.channel(imp, 'cube.translation')['samples']['v']).reshape(-1, 3)
    assert np.allclose(tr_orig, tr_imp, atol=1e-4)

    q_orig = spec.arr(rigid.channel(orig, 'cube.rotation')['samples']['v']).reshape(-1, 4)
    q_imp = spec.arr(rigid.channel(imp, 'cube.rotation')['samples']['v']).reshape(-1, 4)
    for a, b in zip(q_orig, q_imp):
        assert min(np.linalg.norm(a - b), np.linalg.norm(a + b)) < 1e-4


def test_lottie_export_import_roundtrip(tmp_path):
    src = spec.load(os.path.join(SPEC_ASSETS, 'web_reveal_stagger.motionk.json'))
    lt_p = tmp_path / 'anim.json'
    export_lottie(src, str(lt_p))

    imp = from_lottie(str(lt_p))
    assert spec.validate(imp) == []
    assert len(imp['entities']) >= 1
    assert all(e['kind'] == 'layer2d' for e in imp['entities'].values())


def test_spec_cli_import(tmp_path):
    orig = _make_3d_doc()
    usda_p = tmp_path / 'in.usda'
    out_spec = tmp_path / 'out.motionk.json'
    export_usd(orig, str(usda_p))

    res = subprocess.run(
        [sys.executable, '-m', 'motiontrack.spec', 'import', str(usda_p), str(out_spec)],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr or res.stdout
    loaded = spec.load(str(out_spec))
    assert spec.validate(loaded) == []
