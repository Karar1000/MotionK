"""USD import on files MotionK did not write (P15): Blender's exporter, every transform op, units, errors.

Runs with and without `usd-core`: the built-in text reader is always tested, Pixar's library when it is installed,
and then the two are compared with each other."""
import json
import os
import sys

import numpy as np
import pytest

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from motiontrack import spec
from motiontrack.export.lottie import to_lottie
from motiontrack.export.usd import to_usda
from motiontrack.spec import rigid
from motiontrack.spec.importers import from_usda
from motiontrack.spec.usd_stage import UsdReadError, open_stage

try:
    import pxr  # noqa: F401
    HAVE_PXR = True
except ImportError:
    HAVE_PXR = False
needs_pxr = pytest.mark.skipif(not HAVE_PXR, reason='usd-core not installed')
BACKENDS = ['text', pytest.param('pxr', marks=needs_pxr)]
ASSETS = os.path.join(ROOT, 'tests', 'assets', 'usd')
BLENDER = os.path.join(ASSETS, 'blender_scene.usda')
Z_TO_Y = np.array([[1.0, 0, 0], [0, 0, 1], [0, -1, 0]])          # column vectors: (x, y, z) -> (x, z, -y)


def vals(doc, cid, w=3):
    return spec.arr(rigid.channel(doc, cid)['samples']['v']).reshape(-1, w)


def pose(doc, name):
    """(F, 4, 4) column-vector world matrices of an imported entity."""
    n = len(vals(doc, f'{name}.translation'))
    sc = vals(doc, f'{name}.scale') if f'{name}.scale' in {c['id'] for c in doc['channels']} else np.ones((n, 3))
    M = np.tile(np.eye(4), (n, 1, 1))
    M[:, :3, 3] = vals(doc, f'{name}.translation')
    M[:, :3, :3] = [rigid.matrix_from_quat(q) * s for q, s in zip(vals(doc, f'{name}.rotation', 4), sc)]
    return M


def usda(body, meta='upAxis = "Y"\n    metersPerUnit = 1'):
    return f'#usda 1.0\n(\n    {meta}\n)\n{body}\n'


def xform(ops, order, name='a', extra=''):
    lines = '\n'.join(f'    {o}' for o in ops)
    return f'def Xform "{name}"\n{{\n{lines}\n    uniform token[] xformOpOrder = [{", ".join(chr(34) + o + chr(34) for o in order)}]\n{extra}\n}}'


# ---------------------------------------------------------------- a real file from Blender
@pytest.mark.parametrize('backend', BACKENDS)
def test_blender_scene_matches_blenders_own_matrices(backend):
    truth = json.load(open(os.path.join(ASSETS, 'blender_scene_truth.json'), encoding='utf-8'))
    doc = from_usda(BLENDER, backend=backend)
    assert spec.validate(doc) == []
    assert doc['clock']['frame_offset'] == truth['frames'][0]
    assert doc['spaces']['world'] == {'kind': 'world3d', 'up_axis': 'Y', 'meters_per_unit': 1.0}
    kinds = {n: e['kind'] for n, e in doc['entities'].items()}
    assert kinds == {'rig': 'group', 'part': 'object3d', 'still': 'object3d', 'shot_cam': 'camera'}
    for name, rows in truth['z_up_world'].items():
        want = np.array(rows).reshape(-1, 4, 4)
        want[:, :3] = Z_TO_Y @ want[:, :3]
        got = pose(doc, name)
        assert len(got) == (1 if name == 'still' else len(want)), name
        got = np.broadcast_to(got, want.shape)
        assert np.abs(got[:, :3, 3] - want[:, :3, 3]).max() < 1e-6, name          # 0.001 mm
        assert np.abs(got[:, :3, :3] - want[:, :3, :3]).max() < 1e-5, name        # 0.0006 deg


@pytest.mark.parametrize('backend', BACKENDS)
def test_blender_camera_sees_the_part_where_blender_does(backend):
    truth = json.load(open(os.path.join(ASSETS, 'blender_scene_truth.json'), encoding='utf-8'))
    doc = from_usda(BLENDER, backend=backend)
    lens = doc['entities']['shot_cam']['lens']
    assert abs(lens['focal_length_mm'] - truth['lens_mm'][0]) < 1e-4
    assert abs(lens['sensor_mm'][0] - truth['sensor_mm']) < 1e-4
    assert lens['image_px'] == [1920, 1080]
    focal = vals(doc, 'shot_cam.focal_length', 1)[:, 0]
    assert np.abs(focal - truth['lens_mm']).max() < 1e-4
    local = np.linalg.inv(pose(doc, 'shot_cam')) @ pose(doc, 'part')              # part in camera space, -Z forward
    x, y, z = local[:, :3, 3].T
    f = lens['fx'] * focal / focal[0]
    px = np.stack([lens['cx'] + f * x / -z, lens['cy'] - f * y / -z], axis=1)
    assert np.abs(px - np.array(truth['part_px'])).max() < 0.01


# ---------------------------------------------------------------- transform ops
def test_euler_order_pivot_and_inverse_by_hand():
    s = open_stage(usda(xform(
        ['float3 xformOp:rotateXYZ = (90, 0, 90)', 'double3 xformOp:translate:pivot = (1, 0, 0)'],
        ['xformOp:translate:pivot', 'xformOp:rotateXYZ', '!invert!xformOp:translate:pivot'])), backend='text')
    M = s.prims[0].world(0)
    assert np.allclose(np.array([1, 0, 0, 1.0]) @ M, [1, 0, 0, 1])                 # the pivot stays put
    assert np.allclose(np.array([1, 0, 1, 1.0]) @ M, [2, 0, 0, 1])                 # +Z: X turn -> -Y, Z turn -> +X


@needs_pxr
@pytest.mark.filterwarnings('ignore:.*sheared')
def test_text_reader_equals_pixars_library_on_every_op():
    from pxr import Usd, UsdGeom, Sdf
    rng = np.random.default_rng(3)
    vec = lambda lo, hi, n=3: '(' + ', '.join(f'{x:.5g}' for x in rng.uniform(lo, hi, n)) + ')'
    ops, order = [], []

    def unit_quat():
        q = rng.normal(size=4)
        return '(' + ', '.join(f'{x:.8f}' for x in q / np.linalg.norm(q)) + ')'

    def op(decl, value, animated=True, inverse=False):
        typ, name = decl.split()
        ops.append(f'{typ} {name}.timeSamples = {{ 1: {value()}, 4: {value()}, 9.5: {value()}, }}' if animated
                   else f'{typ} {name} = {value()}')
        order.append(('!invert!' if inverse else '') + name)

    body, parent_close = '', ''
    for k, kind in enumerate(['rotateXYZ', 'rotateXZY', 'rotateYXZ', 'rotateYZX', 'rotateZXY', 'rotateZYX']):
        ops, order = [], []
        op('double3 xformOp:translate', lambda: vec(-2, 2))
        op(f'float3 xformOp:{kind}', lambda: vec(-170, 170), inverse=k % 2 == 1)
        op('float xformOp:rotateX:extra', lambda: f'{rng.uniform(-90, 90):.5g}')
        op('double xformOp:rotateY', lambda: f'{rng.uniform(-90, 90):.5g}', animated=False)
        op('half xformOp:rotateZ:a:b', lambda: '45', animated=False, inverse=True)
        op('quatf xformOp:orient', unit_quat)
        op('float3 xformOp:scale', lambda: vec(0.5, 2))
        op('matrix4d xformOp:transform', lambda: '( (1, 0.1, 0, 0), (0, 1, 0.2, 0), (0.3, 0, 1, 0), ' +
           vec(-1, 1, 3)[:-1] + ', 1) )', inverse=k == 2)
        if k == 4:
            order.insert(0, '!resetXformStack!')
        body += xform(ops, order, name=f'p{k}')[:-1]                              # leave it open: the next one nests
        parent_close += '}\n'
    text = usda(body + parent_close, 'upAxis = "Z"')
    mine = open_stage(text, backend='text')
    layer = Sdf.Layer.CreateAnonymous('.usda')
    assert layer.ImportFromString(text)
    stage = Usd.Stage.Open(layer)
    assert len(mine.prims) == 6
    assert (mine.meters_per_unit, mine.up_axis) == (0.01, 'Z')                    # USD's own default unit
    for tc in (0, 1, 2.25, 4, 7, 9.5, 20):
        cache = UsdGeom.XformCache(Usd.TimeCode(tc))
        for p in mine.prims:
            want = np.array(cache.GetLocalToWorldTransform(stage.GetPrimAtPath(p.path)))
            assert np.allclose(p.world(tc), want, atol=1e-4, rtol=1e-5), (p.path, tc)
    a, b = from_usda(text, backend='text'), from_usda(text, backend='pxr')
    assert [c['id'] for c in a['channels']] == [c['id'] for c in b['channels']]
    for ca, cb in zip(a['channels'], b['channels']):
        assert np.allclose(ca['samples']['t'], cb['samples']['t'])


@pytest.mark.parametrize('backend', BACKENDS)
def test_two_keys_a_full_turn_apart_keep_turning(backend):
    doc = from_usda(usda(xform(['float xformOp:rotateY.timeSamples = { 0: 0, 24: 360 }'], ['xformOp:rotateY'])), backend=backend)
    R = pose(doc, 'a')[:, :3, :3]
    assert len(R) == 25
    ang = np.degrees(np.arctan2(R[:, 0, 2], R[:, 0, 0])) % 360
    assert np.allclose(ang[:-1], np.arange(24) * 15, atol=1e-4)


@pytest.mark.parametrize('backend', BACKENDS)
def test_centimetres_z_up_and_separate_frame_rate(backend):
    meta = 'upAxis = "Z"\n    metersPerUnit = 0.01\n    timeCodesPerSecond = 48\n    framesPerSecond = 24\n    startTimeCode = 96\n    endTimeCode = 144'
    doc = from_usda(usda(xform(['double3 xformOp:translate.timeSamples = { 96: (100, 200, 300), 144: (0, 0, 50) }'],
                               ['xformOp:translate']), meta), backend=backend)
    assert np.allclose(vals(doc, 'a.translation')[[0, -1]], [[1, 3, -2], [0, 0.5, 0]])
    assert doc['clock']['rate'] == {'num': 24, 'den': 1} and doc['clock']['frame_offset'] == 48
    assert np.isclose(doc['clock']['duration'], 1.0)
    assert len(vals(doc, 'a.translation')) == 25
    assert np.allclose(vals(doc, 'a.scale'), 1)


@pytest.mark.parametrize('backend', BACKENDS)
def test_mirrored_flat_and_vanishing_scale(backend):
    doc = from_usda(usda(xform(
        ['float3 xformOp:rotateXYZ = (20, 30, 40)', 'float3 xformOp:scale.timeSamples = { 0: (-1, 2, 1), 1: (1, 2, 0), 2: (0, 0, 0), 3: (1, 0, 0) }'],
        ['xformOp:rotateXYZ', 'xformOp:scale'])), backend=backend)
    assert spec.validate(doc) == []
    R = open_stage(usda(xform(['float3 xformOp:rotateXYZ = (20, 30, 40)'], ['xformOp:rotateXYZ'])), backend=backend).prims[0].world(0)[:3, :3].T
    for M, s in zip(pose(doc, 'a'), [(-1, 2, 1), (1, 2, 0), (0, 0, 0), (1, 0, 0)]):
        assert np.allclose(M[:3, :3], R * np.array(s, float), atol=1e-5)


@pytest.mark.parametrize('backend', BACKENDS)
def test_shear_is_kept_as_a_matrix_and_survives_export(backend):
    child = xform(['float3 xformOp:rotateXYZ = (0, 0, 30)', 'double3 xformOp:translate.timeSamples = { 0: (1, 0, 0), 1: (2, 0, 0) }'],
                  ['xformOp:translate', 'xformOp:rotateXYZ'], name='child')
    text = usda(xform(['float3 xformOp:scale = (1, 3, 1)'], ['xformOp:scale'], name='parent', extra=child))
    with pytest.warns(UserWarning, match='sheared'):
        doc = from_usda(text, backend=backend)
    assert spec.validate(doc) == []
    want = np.array([open_stage(text, backend=backend).prims[1].world(tc).T for tc in (0, 1)])
    assert np.allclose(vals(doc, 'child.matrix', 16).reshape(-1, 4, 4), want, atol=1e-6)
    again = open_stage(to_usda(doc), backend=backend)
    p = next(p for p in again.prims if p.name == 'child')
    assert np.allclose([p.world(tc).T for tc in (0, 1)], want, atol=1e-5)


# ---------------------------------------------------------------- files that must not be misread
@pytest.mark.parametrize('text, says', [
    (usda('def Xform "a" ( prepend references = @other.usda@ )\n{\n}'), 'references'),
    (usda('def Xform "a" ( variants = { string v = "x" }\n prepend variantSets = "v" )\n{\n}'), 'variantSets'),
    (usda('', 'subLayers = [ @other.usda@ ]'), 'subLayers'),
    (usda(xform(['float3 xformOp:wobble = (1, 2, 3)'], ['xformOp:wobble'])), 'unknown transform op'),
    (usda(xform([], ['xformOp:translate'])), 'does not define'),
    (usda(xform(['double3 xformOp:translate.spline = { 1: 0 }'], ['xformOp:translate'])), 'spline'),
    (usda(xform(['double3 xformOp:translate.timeSamples = { 1: None, }'], ['xformOp:translate'])), 'blocked'),
    (usda('def Xform "a"\n{\n    double3 xformOp:translate = (1, 2, 3)\n'), 'file ends'),
])
def test_text_reader_refuses_what_it_cannot_read(text, says):
    with pytest.raises(UsdReadError, match=says):
        from_usda(text, backend='text')


@pytest.mark.parametrize('backend', BACKENDS)
def test_broken_text_is_an_error(backend):
    with pytest.raises(UsdReadError):
        from_usda('#usda 1.0\ndef Xform "a"\n{\n    double3 = = (1\n', backend=backend)


def test_missing_and_binary_files(tmp_path):
    with pytest.raises(FileNotFoundError):
        from_usda(str(tmp_path / 'nope.usda'))
    p = tmp_path / 'b.usdc'
    p.write_bytes(b'PXR-USDC\0\0\0')
    with pytest.raises(UsdReadError, match='usd-core'):
        from_usda(str(p), backend='text')


@pytest.mark.parametrize('backend', BACKENDS)
def test_awkward_but_legal_syntax(backend):
    body = '''
class "_proto"
{
    def Xform "hidden"
    {
    }
}
over "ghost"
{
}
def Xform "off" ( active = false )
{
}
def Scope "stuff" (
    """docs with a } and a "quote" inside"""
    customData = { string note = "def Xform \\"fake\\" {" }
)
{
    def Xform "a" ( kind = "component" )   # a comment with a } in it
    {
        custom string note = "xformOp:translate = (9, 9, 9) }"
        double3 xformOp:translate = (1, 2e0, .5) ( doc = "a ) here" )
        rel target = </stuff/a>
        point3f[] pts = [(0, 0, 0), (1, 1, 1)]; int n = 3
        uniform token[] xformOpOrder = [
            "xformOp:translate",  # first
        ]
        def Mesh "geo"
        {
            int[] faceVertexCounts = [3, 3]
        }
    }
}'''
    doc = from_usda(usda(body), backend=backend)
    assert list(doc['entities']) == ['a']
    assert doc['entities']['a']['ref']['usd'] == '/stuff/a/geo'
    assert np.allclose(vals(doc, 'a.translation'), [[1, 2, 0.5]])


def test_ops_without_an_order_are_ignored_like_usd_does():
    with pytest.warns(UserWarning, match='xformOpOrder'):
        doc = from_usda(usda('def Xform "a"\n{\n    double3 xformOp:translate = (1, 2, 3)\n}'), backend='text')
    assert doc['channels'] == []


@needs_pxr
@pytest.mark.parametrize('ext', ['usdc', 'usdz'])
def test_binary_and_packaged_files_give_the_same_motion(tmp_path, ext):
    from pxr import Usd, UsdUtils
    out = str(tmp_path / 's.usdc')
    Usd.Stage.Open(BLENDER).Export(out)
    if ext == 'usdz':
        assert UsdUtils.CreateNewUsdzPackage(out, str(tmp_path / 's.usdz'))
        out = str(tmp_path / 's.usdz')
    dst = str(tmp_path / 'o.motionk.json')
    from motiontrack.spec.__main__ import main
    assert main(['import', out, dst]) == 0
    a, b = from_usda(BLENDER), spec.load(dst)
    for ca, cb in zip(a['channels'], b['channels'], strict=True):
        assert np.allclose(spec.arr(ca['samples']['v']), spec.arr(cb['samples']['v']), atol=1e-7), ca['id']


# ---------------------------------------------------------------- our exporter
@pytest.mark.parametrize('backend', BACKENDS)
def test_exported_camera_has_real_lens_units_and_keeps_its_principal_point(backend):
    doc = spec.new_doc()
    lens = {'projection': 'perspective', 'image_px': [1920, 1080], 'fx': 2860.4, 'fy': 2860.4, 'cx': 1001.5, 'cy': 500.25}
    doc['spaces'] = {'world': {'kind': 'world3d', 'up_axis': 'Y', 'meters_per_unit': 1.0}}
    doc['entities'] = {'cam': {'kind': 'camera', 'space': 'world', 'lens': lens},
                       'mm': {'kind': 'camera', 'space': 'world', 'lens': {'focal_length_mm': 50, 'sensor_mm': [24, 18]}}}
    out = from_usda(to_usda(doc), backend=backend)
    got = out['entities']['cam']['lens']
    for k in ('fx', 'fy', 'cx', 'cy'):
        assert abs(got[k] - lens[k]) < 0.02, k
    assert abs(got['focal_length_mm'] - 2860.4 * 36 / 1920) < 1e-3
    assert abs(out['entities']['mm']['lens']['focal_length_mm'] - 50) < 1e-3
    assert np.allclose(out['entities']['mm']['lens']['sensor_mm'], [24, 18], atol=1e-3)


def test_lottie_refuses_a_document_without_2d_layers():
    with pytest.raises(ValueError, match='layer2d'):
        to_lottie(spec.load(os.path.join(ROOT, 'tests', 'assets', 'spec', 'object_and_camera_3d.motionk.json')))
