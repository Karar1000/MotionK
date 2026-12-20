"""P13 motion spec: schema, curve maths, and the two round trips (3D solver output, website analysis)."""
import glob
import json
import math
import os

import numpy as np
import pytest

from motiontrack import spec
from motiontrack.spec import rigid, web as spec_web
from motiontrack.spec.curves import cubic_bezier, spring, steps, ease, eval_keys

HERE = os.path.dirname(__file__)
EX = os.path.join(HERE, 'assets', 'spec')


# ---------------------------------------------------------------- schema + semantic validation
@pytest.mark.parametrize('path', sorted(glob.glob(os.path.join(EX, '*.motionk.json'))))
def test_examples_are_valid(path):
    doc = spec.load(path)
    assert spec.validate(doc) == []
    for cid, (err, stated, ok) in spec.check_fit(doc).items():
        assert ok, f'{cid}: curve error {err} > stated {stated}'


@pytest.mark.parametrize('path', sorted(glob.glob(os.path.join(EX, 'broken', '*.motionk.json'))))
def test_broken_examples_are_rejected(path):
    doc = spec.load(path)
    assert spec.validate(doc), f'{os.path.basename(path)} should not validate'


# ---------------------------------------------------------------- curve maths
def test_cubic_bezier_matches_web_fitter():
    from motiontrack.web.fit import _cubic_bezier_eval
    x = np.linspace(0, 1, 501)
    for p in ([0.25, 0.1, 0.25, 1.0], [0.16, 1, 0.3, 1], [0.68, -0.55, 0.27, 1.55], [0, 0, 1, 1]):
        assert np.abs(cubic_bezier(p, x) - _cubic_bezier_eval(x, *p)).max() < 1e-9


def test_gsap_named_eases_match_web_fitter():
    from motiontrack.web.fit import eval_easing, NAMED_EASINGS
    x = np.linspace(0, 1, 257)
    for name, _, _ in NAMED_EASINGS:
        if name == 'linear':
            continue
        e = {'type': 'named', 'family': 'gsap', 'name': name, 'approx': {'type': 'linear'}}
        assert np.abs(ease(e, x) - eval_easing(name, x)).max() < 1e-12, name


def test_css_steps():
    x = np.array([0.0, 0.1, 0.25, 0.5, 0.99, 1.0])
    assert np.allclose(steps(4, 'jump-end', x), [0, 0, 0.25, 0.5, 0.75, 1.0])
    assert np.allclose(steps(4, 'jump-start', x), [0.25, 0.25, 0.5, 0.75, 1.0, 1.0])
    assert np.allclose(steps(2, 'jump-both', np.array([0, 0.5, 1.0])), [1 / 3, 2 / 3, 1.0])
    assert np.allclose(steps(3, 'jump-none', np.array([0, 0.4, 0.99, 1.0])), [0, 0.5, 1.0, 1.0])


def test_springs():
    t = np.linspace(0, 2, 2001)
    crit = spring({'type': 'spring', 'stiffness': 100, 'damping': 20, 'mass': 1}, t)     # zeta = 1
    assert np.allclose(crit, 1 - np.exp(-10 * t) * (1 + 10 * t))
    assert crit.max() <= 1 + 1e-12                                                     # no overshoot
    bouncy = spring({'type': 'spring', 'duration': 0.5, 'bounce': 0.3}, t)
    zeta = 0.7                                                                         # = 1 - bounce
    peak = 1 + math.exp(-math.pi * zeta / math.sqrt(1 - zeta ** 2))                    # textbook overshoot
    assert abs(bouncy.max() - peak) < 1e-5 and abs(bouncy[-1] - 1) < 1e-3              # overshoots, settles
    over = spring({'type': 'spring', 'duration': 0.5, 'bounce': -0.5}, t)
    assert over.max() <= 1 + 1e-12 and np.all(np.diff(over) >= -1e-12)


def test_bezier_keys_handles_and_quaternion_slerp():
    keys = [{'t': 0, 'v': 0, 'interp': 'bezier', 'out': [1 / 3, 0]}, {'t': 1, 'v': 1, 'in': [-1 / 3, 0]}]
    y = eval_keys(keys, np.linspace(0, 1, 101))
    assert abs(y[50] - 0.5) < 1e-12 and y[10] < 0.1 and np.all(np.diff(y) >= 0)   # ease-in-out, symmetric
    q1 = [0, math.sin(math.pi / 4), 0, math.cos(math.pi / 4)]
    q = eval_keys([{'t': 0, 'v': [0, 0, 0, 1], 'interp': 'slerp'}, {'t': 1, 'v': q1}], [0.5], 'quat')
    assert np.allclose(q[0], [0, math.sin(math.pi / 8), 0, math.cos(math.pi / 8)])


# ---------------------------------------------------------------- 3D round trip
def _random_motion(F=40, seed=1):
    rng = np.random.default_rng(seed)
    w = np.cumsum(rng.normal(0, 0.15, (F, 3)), 0)
    objects = {}
    for name, s in (('a', 1.0), ('b', 0.37)):
        rows = []
        for i in range(F):
            th = np.linalg.norm(w[i]); k = w[i] / th
            Kx = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
            R = np.eye(3) + math.sin(th) * Kx + (1 - math.cos(th)) * Kx @ Kx
            M = np.eye(4); M[:3, :3] = (s * R).T; M[3, :3] = rng.normal(0, 0.3, 3)
            rows.append(M.reshape(16))
        objects[name] = {'model': 'rigid3d', 'scale': s, 'world_rows': rows, 'quality': {'iou': [0.9] * F}}
    K = np.array([[1500.0, 0, 959.5], [0, 1500.0, 539.5], [0, 0, 1]])
    return {'format': 'motiontrack/1', 'fps': 24, 'frames': list(range(138, 138 + F)), 'objects': objects,
            'camera': {'W': 1920, 'H': 1080, 'K': K, 'R_wc': np.diag([1.0, -1, -1]), 't_wc': [0, 0, 3.0]}}


def test_rigid_round_trip_is_exact(tmp_path):
    from motiontrack.export.houdini import to_houdini_keys
    mt = _random_motion()
    doc = rigid.from_motion_io(mt)
    assert spec.validate(doc) == []
    path = tmp_path / 'shot.motionk.json'
    spec.save(doc, str(path), buffer_min=16)                      # forces the binary sidecar
    assert (tmp_path / 'shot.motionk.bin').exists()
    doc2 = spec.load(str(path))
    assert spec.validate(doc2) == []
    for name, ob in mt['objects'].items():
        M0 = np.asarray(ob['world_rows']).reshape(-1, 4, 4)
        M1 = rigid.to_world_rows(doc2, name)
        assert np.abs(M0 - M1).max() < 1e-12
        k0, k1 = to_houdini_keys(M0, [0.1, 0.2, 0.3]), to_houdini_keys(M1, [0.1, 0.2, 0.3])
        assert max(np.abs(np.array(k0[k]) - np.array(k1[k])).max() for k in k0) < 1e-9
    q = spec.arr(rigid.channel(doc2, 'a.rotation')['samples']['v']).reshape(-1, 4)
    assert np.all(np.sum(q[1:] * q[:-1], 1) > 0)                 # sign-continuous quaternions
    cam = doc2['entities']['camera']
    assert cam['lens']['fx'] == 1500.0
    qc = spec.arr(rigid.channel(doc2, 'camera.rotation')['samples']['v'])
    Rc = rigid.matrix_from_quat(qc)
    assert np.allclose(Rc @ [0, 0, -1], [0, 0, -1]) and np.allclose(Rc @ [0, 1, 0], [0, 1, 0])  # GL axes
    assert np.allclose(spec.arr(rigid.channel(doc2, 'camera.translation')['samples']['v']), [0, 0, 3.0])
    assert rigid.channel(doc2, 'camera.rotation')['provenance']['origin'] == 'declared'     # given, not solved


# ---------------------------------------------------------------- web round trip
def _synthetic_capture(fps=60, F=60):
    """Measured layers like motiontrack.web.measure.measure_layers returns, with known motion:
    a hero that rises with power2.out, three cards that fade in on a 100 ms stagger, and a badge that pops
    up and back down (no net change: P7 cannot express it, so it must survive as exact samples)."""
    from motiontrack.web.fit import eval_easing
    t_ms = np.arange(F) * 1000.0 / fps

    def tween(t0, dur, a, b, name):
        p = np.clip((t_ms - t0) / dur, 0, 1)
        return a + (b - a) * eval_easing(name, p)

    def layer(lid, **props):
        base = {k: np.full(F, v) for k, v in dict(x=100.0, y=100.0, width=200.0, height=50.0, tx=0.0, ty=0.0,
                                                    scaleX=1.0, scaleY=1.0, rotation=0.0, opacity=1.0,
                                                    blur=0.0).items()}
        base.update(props)
        return {'id': lid, 'tag': 'div', 'present': np.ones(F, bool), 'props': base}

    layers = {'#hero': layer('#hero', ty=tween(100, 500, 40.0, 0.0, 'power2.out'),
                             opacity=tween(100, 500, 0.0, 1.0, 'power2.out'))}
    for i in range(3):
        layers[f'.card{i}'] = layer(f'.card{i}', opacity=tween(200 + 100 * i, 300, 0.0, 1.0, 'power1.out'))
    bump = 12.0 * np.sin(np.clip((t_ms - 100) / 400, 0, 1) * math.pi)
    layers['#badge'] = layer('#badge', ty=bump)
    manifest = {'clock': {'fps': fps, 'frame_count': F},                  # same layout as recorder.py writes
                'viewport': {'css_width': 800, 'css_height': 600, 'device_pixel_ratio': 1.0},
                'source': {'kind': 'browser', 'url': 'file:///fixture.html'}}
    return {'manifest': manifest, 'times_ms': t_ms, 'layers': layers}


def test_web_round_trip_reproduces_the_code(tmp_path):
    from motiontrack.web.fit import fit_layers
    from motiontrack.web.codegen import emit_gsap, emit_css, emit_override_js
    measured = _synthetic_capture()
    program = fit_layers(measured, px_tol=0.5)
    assert program['staggers'], 'fixture should produce a stagger'
    doc = spec_web.from_web(measured, program, tols={'ty': 0.5, 'opacity': 0.005})
    assert spec.validate(doc) == []
    for cid, (err, stated, ok) in spec.check_fit(doc).items():
        assert ok, f'{cid}: {err} > {stated}'
    spec.save(doc, str(tmp_path / 'site.motionk.json'))
    doc2 = spec.load(str(tmp_path / 'site.motionk.json'))
    assert spec.validate(doc2) == []
    prog2 = spec_web.to_program(doc2)
    assert emit_gsap(prog2) == emit_gsap(program)
    assert emit_css(prog2) == emit_css(program)

    def payload(js):
        s = js[js.index('{'):]
        return s
    a, b = emit_override_js(prog2), emit_override_js(program)
    nums = lambda s: np.array([float(x) for x in __import__('re').findall(r'-?\d+\.?\d*(?:e-?\d+)?', s)])
    assert len(nums(a)) == len(nums(b)) and np.abs(nums(a) - nums(b)).max() < 1e-9
    # nothing measured is lost: the up-and-back badge has no tween but keeps its exact samples
    cov = dict(spec_web.coverage(doc2))
    assert '#badge|translation.y' in cov and cov['#badge|translation.y'] > 11.9
    # constant properties are kept as rest values
    assert doc2['entities']['#hero']['rest']['layout.width'] == 200.0
    assert doc2['spaces']['viewport']['width'] == 800 and doc2['asset']['source']['uri'] == 'file:///fixture.html'


def test_missing_values_rates_and_quaternion_sign(tmp_path):
    from motiontrack.spec.io import exact_rate
    assert exact_rate(24) == (24, 1) and exact_rate(23.976) == (24000, 1001) and exact_rate(29.97) == (30000, 1001)
    doc = spec.new_doc(rate=23.976)
    doc['entities']['a'] = {'kind': 'layer2d'}
    q = np.array([0, 0, 0, 1.0, 0, 0, 0, -1.0])                          # same rotation, opposite sign
    doc['channels'] = [
        {'id': 'a.o', 'target': 'a', 'property': 'opacity', 'type': 'scalar',
         'samples': {'t': np.array([0, 0.5, 1.0]), 'v': np.array([0, np.nan, 1.0])}},
        {'id': 'a.r', 'target': 'a', 'property': 'rotation', 'type': 'quat', 'samples': {'t': np.array([0, 1.0]), 'v': q},
         'curve': {'keys': [{'t': 0, 'v': [0, 0, 0, 1], 'interp': 'slerp'}, {'t': 1, 'v': [0, 0, 0, 1]}]},
         'fit': {'max_err': 0.0}}]
    assert spec.validate(doc) == []
    spec.save(doc, str(tmp_path / 'm.motionk.json'))                     # strict JSON: NaN must become null
    raw = json.loads((tmp_path / 'm.motionk.json').read_text(encoding='utf-8'))
    assert raw['channels'][0]['samples']['v'] == [0.0, None, 1.0] and raw['clock']['rate'] == {'num': 24000, 'den': 1001}
    doc2 = spec.load(str(tmp_path / 'm.motionk.json'))
    assert spec.validate(doc2) == [] and spec.check_fit(doc2)['a.r'][2]
