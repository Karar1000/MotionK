"""Tests for P16 driver fitting: scroll maps, springs, pointer followers, inertia, beats, and spec attachment."""
import os
import sys

import numpy as np

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from motiontrack import spec
from motiontrack.spec.curves import spring
from motiontrack.spec.drivers import (
    attach_scroll_driver,
    detect_beat_times,
    fit_follower,
    fit_inertia,
    fit_scroll_map,
    fit_spring_response,
    simulate_follower,
)


def test_fit_scroll_map_clamped():
    scroll = np.linspace(0.0, 1200.0, 61)
    u = np.clip((scroll - 200.0) / 600.0, 0.0, 1.0)
    y = -300.0 * u
    fit = fit_scroll_map(scroll, y, clamp=True)
    assert abs(fit['range_in'][0] - 200.0) < 2.0
    assert abs(fit['range_in'][1] - 800.0) < 2.0
    assert abs(fit['range_out'][0] - 0.0) < 0.5
    assert abs(fit['range_out'][1] - (-300.0)) < 0.5
    assert fit['max_err'] < 1.0


def test_fit_spring_response_recovers_params():
    t = np.linspace(0.0, 1.0, 61)
    y = 20.0 + 180.0 * spring({'stiffness': 250.0, 'damping': 20.0, 'mass': 1.0}, t)
    fit = fit_spring_response(t, y)
    assert fit['max_err'] < 0.2
    assert abs(fit['stiffness'] - 250.0) < 5.0
    assert abs(fit['damping'] - 20.0) < 1.0


def test_fit_follower_recovers_pointer_spring():
    t = np.linspace(0.0, 1.5, 91)
    target = np.where(t < 0.2, 0.0, np.where(t < 0.8, 300.0, 120.0))
    y = simulate_follower(t, target, stiffness=300.0, damping=30.0, mass=1.0, y0=0.0)
    fit = fit_follower(t, target, y)
    assert fit['max_err'] < 0.5
    assert abs(fit['stiffness'] - 300.0) < 5.0
    assert abs(fit['damping'] - 30.0) < 1.0


def test_fit_inertia_and_beats():
    t = np.linspace(0.0, 1.2, 73)
    y = 10.0 + 400.0 * 0.25 * (1.0 - np.exp(-t / 0.25))
    fit = fit_inertia(t, y)
    assert fit['max_err'] < 1e-3
    assert abs(fit['tau'] - 0.25) < 1e-3

    # 120 BPM = beat every 0.5 s
    tb = np.linspace(0.0, 2.5, 251)
    energy = np.zeros_like(tb)
    for bt in (0.5, 1.0, 1.5, 2.0):
        energy += np.exp(-0.5 * ((tb - bt) / 0.03) ** 2)
    b = detect_beat_times(tb, energy)
    assert len(b['beats_s']) == 4
    assert abs(b['bpm'] - 120.0) < 2.0


def test_attach_scroll_driver_valid_spec():
    doc = spec.new_doc(rate=60)
    doc['spaces'] = {'viewport': {'kind': 'screen', 'width': 1440, 'height': 900}}
    doc['entities'] = {'hero': {'kind': 'layer2d', 'space': 'viewport'}}
    t = np.linspace(0.0, 1.0, 21)
    scroll = np.linspace(0.0, 900.0, 21)
    out = -300.0 * (scroll / 900.0)
    attach_scroll_driver(doc, 'scroll.page', 'hero', 'translation.y', t, scroll, out)
    assert spec.validate(doc) == []
