"""Tests for P18 style library: extract, blend, retime, retarget, and generate_from_style."""
import os
import sys

import numpy as np

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from motiontrack import spec
from motiontrack.spec.analysis import detect_patterns
from motiontrack.spec.style import (
    blend_styles,
    extract_style,
    generate_from_style,
    retarget_spec,
    retime_spec,
)

SPEC_ASSETS = os.path.join(ROOT, 'tests', 'assets', 'spec')


def test_extract_blend_and_generate_style():
    src = spec.load(os.path.join(SPEC_ASSETS, 'web_reveal_stagger.motionk.json'))
    s_ref = extract_style(src, name='ref')
    s_snappy = {
        'name': 'snappy',
        'duration_ms': 220.0,
        'stagger_ms': 40.0,
        'easing_name': 'expo.out',
        'bezier': [0.19, 1.0, 0.22, 1.0],
        'move_y_frac': 0.03,
        'opacity_from': 0.0,
        'opacity_to': 1.0,
    }
    blended = blend_styles(s_ref, s_snappy, alpha=0.5)
    assert abs(blended['duration_ms'] - 0.5 * (s_ref['duration_ms'] + 220.0)) < 1e-6

    gen = generate_from_style(blended, ['.a', '.b', '.c'], pattern='fade-up-reveal', viewport=(1280, 720))
    assert spec.validate(gen) == []
    pats = {p['pattern'] for p in detect_patterns(gen)}
    assert 'staggered-group' in pats
    assert 'fade-up-reveal' in pats


def test_retime_and_retarget_spec():
    style = {
        'name': 'demo',
        'duration_ms': 400.0,
        'stagger_ms': 80.0,
        'easing_name': 'power2.out',
        'bezier': [0.215, 0.61, 0.355, 1.0],
        'move_y_frac': 0.05,
    }
    doc = generate_from_style(style, ['.old1', '.old2'], viewport=(1000, 1000))
    assert abs(doc['clock']['duration'] - 0.48) < 1e-6

    # 2x faster -> duration halves
    fast = retime_spec(doc, speed=2.0)
    assert spec.validate(fast) == []
    assert abs(fast['clock']['duration'] - 0.24) < 1e-6

    # Retarget IDs and scale displacement by 2x
    rt = retarget_spec(doc, {'.old1': '.new1', '.old2': '.new2'}, scale=2.0)
    assert spec.validate(rt) == []
    assert set(rt['entities'].keys()) == {'.new1', '.new2'}
    ch_y = next(c for c in rt['channels'] if c['id'] == '.new1|translation.y')
    assert abs(ch_y['curve']['keys'][0]['v'] - 100.0) < 1e-6
