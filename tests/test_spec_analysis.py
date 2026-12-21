"""Tests for P17 MotionK spec analysis: tokens, named patterns, quality checks, and compare_specs."""
import os
import sys

import numpy as np

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from motiontrack import spec
from motiontrack.spec.analysis import (
    compare_specs,
    describe_motion,
    detect_patterns,
    extract_tokens,
    quality_checks,
)

SPEC_ASSETS = os.path.join(ROOT, 'tests', 'assets', 'spec')


def _make_ui_doc():
    doc = spec.new_doc(rate=60)
    doc['clock']['duration'] = 0.5
    doc['spaces'] = {'viewport': {'kind': 'screen', 'width': 1440, 'height': 900, 'device_pixel_ratio': 1}}
    doc['entities'] = {
        'hero': {'kind': 'layer2d', 'space': 'viewport'},
        'card1': {'kind': 'layer2d', 'space': 'viewport'},
        'card2': {'kind': 'layer2d', 'space': 'viewport'},
    }
    doc['channels'] = [
        # Fade-up reveal on hero (good ease-out)
        {
            'id': 'hero|opacity', 'target': 'hero', 'property': 'opacity', 'type': 'scalar', 'unit': '1',
            'curve': {'keys': [{'t': 0.0, 'v': 0.0, 'interp': 'easing', 'easing': {'type': 'linear'}}, {'t': 0.4, 'v': 1.0}]},
        },
        {
            'id': 'hero|ty', 'target': 'hero', 'property': 'translation.y', 'type': 'scalar', 'unit': 'px',
            'curve': {'keys': [{'t': 0.0, 'v': 40.0, 'interp': 'easing', 'easing': {'type': 'named', 'family': 'gsap', 'name': 'power2.out'}}, {'t': 0.4, 'v': 0.0}]},
        },
        # Linear spatial motion + large translation (>=150 px) triggers both warnings
        {
            'id': 'card1|tx', 'target': 'card1', 'property': 'translation.x', 'type': 'scalar', 'unit': 'px',
            'curve': {'keys': [{'t': 0.0, 'v': 0.0, 'interp': 'easing', 'easing': {'type': 'linear'}}, {'t': 0.5, 'v': 220.0}]},
        },
        # Too-fast duration (<80 ms)
        {
            'id': 'card2|opacity', 'target': 'card2', 'property': 'opacity', 'type': 'scalar', 'unit': '1',
            'curve': {'keys': [{'t': 0.0, 'v': 0.0, 'interp': 'easing', 'easing': {'type': 'linear'}}, {'t': 0.05, 'v': 1.0}]},
        },
    ]
    doc['animations'] = {
        'stagger_cards': {
            'type': 'stagger', 'targets': ['card1', 'card2'], 'each': 0.08, 'duration': 0.4,
            'easing': {'type': 'named', 'family': 'gsap', 'name': 'power2.out'},
        }
    }
    return doc


def test_extract_tokens_and_patterns():
    doc = _make_ui_doc()
    tokens = extract_tokens(doc)
    assert tokens['fps'] == 60.0
    assert 'power2.out' in tokens['easings']
    assert 80.0 in tokens['stagger_steps_ms']
    assert 400.0 in tokens['durations_ms']

    pats = {p['pattern'] for p in detect_patterns(doc)}
    assert 'fade-up-reveal' in pats
    assert 'staggered-group' in pats


def test_quality_checks_flags_issues():
    doc = _make_ui_doc()
    codes = {i['code'] for i in quality_checks(doc)}
    assert 'linear_spatial_easing' in codes
    assert 'reduced_motion_check' in codes
    assert 'duration_too_fast' in codes


def test_describe_and_compare_committed_examples():
    for name in ('object_and_camera_3d.motionk.json', 'web_reveal_stagger.motionk.json'):
        doc = spec.load(os.path.join(SPEC_ASSETS, name))
        desc = describe_motion(doc)
        assert isinstance(desc['summary'], str) and len(desc['summary']) > 10
        assert desc['entities'] == len(doc['entities'])

    a = _make_ui_doc()
    b = _make_ui_doc()
    b['channels'][1]['curve']['keys'][-1]['v'] = 2.0  # slight 2 px shift
    diff = compare_specs(a, b)
    assert diff['shared_channels'] == 4
    assert diff['channel_diffs']['hero|ty']['max_err'] == 2.0
    assert diff['channel_diffs']['card1|tx']['max_err'] == 0.0
