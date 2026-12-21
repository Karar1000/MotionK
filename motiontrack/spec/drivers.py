"""Driver fitting and simulation for MotionK spec v1 (P16).

Supports motion driven by scroll, pointer, hover/click state, or music beats rather than time alone:
  - `fit_scroll_map`:       piecewise-clamped linear scrub mapping (`range_in` -> `range_out`)
  - `fit_spring_response`:  step-response spring fit (`stiffness`, `damping`, `mass`) reusing `curves.spring`
  - `fit_follower`:         spring-damper ODE fit driven by arbitrary target signal (e.g. pointer / smooth scroll)
  - `fit_inertia`:          exponential momentum-decay fit (`y0`, `v0`, `tau`)
  - `detect_beat_times`:    onset/beat impulse detector with BPM estimate
  - `attach_scroll_driver`: write a validated scroll-mapped driver + trigger + animation into a spec v1 doc
"""
import math

import numpy as np
from scipy.optimize import least_squares

from .curves import spring, spring_params


def fit_scroll_map(driver_v, output_v, clamp=True, eps=1e-4):
    """Fit a clamped linear scrub mapping from driver values (e.g. scroll px) to output values.

    Returns dict: {'range_in': [x0, x1], 'range_out': [y0, y1], 'clamp': bool, 'max_err': float, 'rmse': float}.
    """
    x = np.asarray(driver_v, dtype=np.float64)
    y = np.asarray(output_v, dtype=np.float64)
    ok = np.isfinite(x) & np.isfinite(y)
    x, y = x[ok], y[ok]
    if len(x) < 2:
        raise ValueError('Need at least 2 finite samples to fit a scroll map')

    order = np.argsort(x)
    x, y = x[order], y[order]

    y_min_end, y_max_end = float(y[0]), float(y[-1])
    span = abs(y_max_end - y_min_end)
    if span <= eps:
        return {
            'range_in': [float(x[0]), float(x[-1])],
            'range_out': [y_min_end, y_max_end],
            'clamp': bool(clamp),
            'max_err': float(np.max(np.abs(y - y_min_end))),
            'rmse': float(np.sqrt(np.mean((y - y_min_end) ** 2))),
        }

    # Trim leading/trailing flat clamped plateaus
    tol = max(eps, span * 1e-3)
    active = np.nonzero((np.abs(y - y_min_end) > tol) & (np.abs(y - y_max_end) > tol))[0]
    if len(active) >= 2:
        x_lo, x_hi = float(x[active[0]]), float(x[active[-1]])
        y_lo, y_hi = float(y[active[0]]), float(y[active[-1]])
        # Linear fit on the interior active region, then extrapolate back to y_min_end / y_max_end
        slope, intercept = np.polyfit(x[active], y[active], 1)
        if abs(slope) > 1e-12:
            x0 = (y_min_end - intercept) / slope
            x1 = (y_max_end - intercept) / slope
            if x1 > x0:
                x_in0, x_in1 = float(x0), float(x1)
            else:
                x_in0, x_in1 = float(x[0]), float(x[-1])
        else:
            x_in0, x_in1 = x_lo, x_hi
    else:
        x_in0, x_in1 = float(x[0]), float(x[-1])

    def resid(params):
        ri0, ri1, ro0, ro1 = params
        u = (x - ri0) / max(ri1 - ri0, 1e-9)
        if clamp:
            u = np.clip(u, 0.0, 1.0)
        return (ro0 + u * (ro1 - ro0)) - y

    opt = least_squares(
        resid,
        x0=[x_in0, x_in1, y_min_end, y_max_end],
        bounds=([float(x[0]) - 1e-6, float(x[0]) + 1e-5, -np.inf, -np.inf],
                [float(x[-1]) - 1e-5, float(x[-1]) + 1e-6, np.inf, np.inf]),
    )
    ri0, ri1, ro0, ro1 = [float(v) for v in opt.x]
    u = (x - ri0) / max(ri1 - ri0, 1e-9)
    if clamp:
        u = np.clip(u, 0.0, 1.0)
    err = np.abs((ro0 + u * (ro1 - ro0)) - y)
    return {
        'range_in': [ri0, ri1],
        'range_out': [ro0, ro1],
        'clamp': bool(clamp),
        'max_err': float(np.max(err)),
        'rmse': float(np.sqrt(np.mean(err ** 2))),
    }


def fit_spring_response(t, y, y_start=None, y_target=None, mass=1.0):
    """Fit a step-response damped spring using `motiontrack.spec.curves.spring`."""
    t = np.asarray(t, dtype=np.float64)
    y = np.asarray(y, dtype=np.float64)
    ok = np.isfinite(t) & np.isfinite(y)
    t, y = t[ok], y[ok]
    if len(t) < 4:
        raise ValueError('Need at least 4 samples to fit a spring response')

    t_rel = t - t[0]
    y0 = float(y[0] if y_start is None else y_start)
    y1 = float(y[-1] if y_target is None else y_target)
    dy = y1 - y0
    if abs(dy) < 1e-9:
        return {'type': 'spring', 'stiffness': 0.0, 'damping': 0.0, 'mass': float(mass), 'max_err': 0.0, 'rmse': 0.0}

    def resid(params):
        k, c = params
        p = spring({'stiffness': k, 'damping': c, 'mass': mass}, t_rel)
        return (y0 + dy * p) - y

    # Try two initial guesses (underdamped & near-critically damped) and pick the better fit
    best_opt = None
    for x0 in ([180.0, 18.0], [300.0, 35.0], [100.0, 8.0]):
        opt = least_squares(resid, x0=x0, bounds=([1.0, 0.1], [5000.0, 500.0]))
        if best_opt is None or opt.cost < best_opt.cost:
            best_opt = opt

    k_fit, c_fit = [float(v) for v in best_opt.x]
    pred = y0 + dy * spring({'stiffness': k_fit, 'damping': c_fit, 'mass': mass}, t_rel)
    err = np.abs(pred - y)
    w0, zeta, _ = spring_params({'stiffness': k_fit, 'damping': c_fit, 'mass': mass})
    return {
        'type': 'spring',
        'stiffness': k_fit,
        'damping': c_fit,
        'mass': float(mass),
        'omega0': float(w0),
        'zeta': float(zeta),
        'max_err': float(np.max(err)),
        'rmse': float(np.sqrt(np.mean(err ** 2))),
    }


def simulate_follower(t, target_v, stiffness, damping, mass=1.0, y0=None, v0=0.0):
    """Integrate a spring-damper follower driven by an arbitrary target signal `target_v(t)`.

    Uses small fixed substeps (<= 2 ms) with semi-implicit Euler so stiff springs remain stable.
    """
    t = np.asarray(t, dtype=np.float64)
    tgt = np.asarray(target_v, dtype=np.float64)
    out = np.empty_like(tgt, dtype=np.float64)
    y = float(tgt[0] if y0 is None else y0)
    v = float(v0)
    out[0] = y
    for i in range(1, len(t)):
        dt_total = float(t[i] - t[i - 1])
        if dt_total <= 0:
            out[i] = y
            continue
        n_sub = max(1, int(math.ceil(dt_total / 0.002)))
        dt = dt_total / n_sub
        t_prev = float(tgt[i - 1])
        t_curr = float(tgt[i])
        for s in range(n_sub):
            alpha = (s + 1) / n_sub
            tg = t_prev + alpha * (t_curr - t_prev)
            acc = (stiffness * (tg - y) - damping * v) / mass
            v += acc * dt
            y += v * dt
        out[i] = y
    return out


def fit_follower(t, target_v, output_v, mass=1.0):
    """Fit a spring-damper follower model to `(t, target_v) -> output_v`."""
    t = np.asarray(t, dtype=np.float64)
    tgt = np.asarray(target_v, dtype=np.float64)
    y = np.asarray(output_v, dtype=np.float64)
    if len(t) < 4:
        raise ValueError('Need at least 4 samples to fit a follower')

    y0 = float(y[0])

    def resid(params):
        k, c = params
        return simulate_follower(t, tgt, k, c, mass=mass, y0=y0) - y

    opt = least_squares(resid, x0=[220.0, 24.0], bounds=([1.0, 0.1], [5000.0, 500.0]))
    k_fit, c_fit = [float(v) for v in opt.x]
    pred = simulate_follower(t, tgt, k_fit, c_fit, mass=mass, y0=y0)
    err = np.abs(pred - y)
    return {
        'type': 'spring',
        'stiffness': k_fit,
        'damping': c_fit,
        'mass': float(mass),
        'max_err': float(np.max(err)),
        'rmse': float(np.sqrt(np.mean(err ** 2))),
    }


def fit_inertia(t, y):
    """Fit exponential inertia / momentum decay: y(t) = y0 + v0 * tau * (1 - exp(-t / tau))."""
    t = np.asarray(t, dtype=np.float64)
    y = np.asarray(y, dtype=np.float64)
    t_rel = t - t[0]
    y0_init = float(y[0])
    v0_init = float((y[1] - y[0]) / max(t_rel[1], 1e-6)) if len(y) > 1 else 0.0
    tau_init = max(float(t_rel[-1]) * 0.3, 0.05)

    def resid(params):
        y0, v0, tau = params
        return (y0 + v0 * tau * (1.0 - np.exp(-t_rel / max(tau, 1e-6)))) - y

    opt = least_squares(
        resid,
        x0=[y0_init, v0_init, tau_init],
        bounds=([-np.inf, -np.inf, 1e-3], [np.inf, np.inf, 60.0]),
    )
    y0, v0, tau = [float(v) for v in opt.x]
    pred = y0 + v0 * tau * (1.0 - np.exp(-t_rel / tau))
    err = np.abs(pred - y)
    return {
        'y0': y0,
        'v0': v0,
        'tau': tau,
        'max_err': float(np.max(err)),
        'rmse': float(np.sqrt(np.mean(err ** 2))),
    }


def detect_beat_times(t, energy, min_interval_s=0.2, rel_thresh=0.5):
    """Detect beat onset times from a 1D energy envelope and estimate BPM."""
    t = np.asarray(t, dtype=np.float64)
    e = np.asarray(energy, dtype=np.float64)
    if len(t) < 3:
        return {'beats_s': [], 'bpm': 0.0}
    peak_max = float(np.max(e))
    if peak_max <= 1e-9:
        return {'beats_s': [], 'bpm': 0.0}
    thresh = rel_thresh * peak_max
    beats = []
    for i in range(1, len(e) - 1):
        if e[i] >= thresh and e[i] >= e[i - 1] and e[i] > e[i + 1]:
            if not beats or (t[i] - beats[-1]) >= min_interval_s:
                beats.append(float(t[i]))
    bpm = 0.0
    if len(beats) >= 2:
        med_dt = float(np.median(np.diff(beats)))
        if med_dt > 1e-6:
            bpm = 60.0 / med_dt
    return {'beats_s': beats, 'bpm': bpm}


def attach_scroll_driver(doc, driver_id, entity_id, prop, driver_t, driver_v, out_v, unit='px', clamp=True):
    """Fit a scroll map and attach driver, trigger, animation, and channel to a spec v1 document."""
    fit = fit_scroll_map(driver_v, out_v, clamp=clamp)
    doc.setdefault('drivers', {})[driver_id] = {
        'kind': 'scroll',
        'axis': 'y',
        'unit': unit,
        'signal': {'t': [float(v) for v in driver_t], 'v': [float(v) for v in driver_v]},
    }
    trig_id = f'trig.{entity_id}.{prop}'
    anim_id = f'anim.{entity_id}.{prop}'
    ri0, ri1 = fit['range_in']
    ro0, ro1 = fit['range_out']
    doc.setdefault('triggers', {})[trig_id] = {
        'on': 'scroll-range',
        'driver': driver_id,
        'start': ri0,
        'end': ri1,
        'mode': 'scrub',
    }
    doc.setdefault('animations', {})[anim_id] = {
        'type': 'map',
        'target': entity_id,
        'input': driver_id,
        'range_in': [ri0, ri1],
        'property': prop,
        'range_out': [ro0, ro1],
        'clamp': bool(clamp),
        'trigger': trig_id,
    }
    doc.setdefault('channels', []).append({
        'id': f'{entity_id}.{prop}',
        'target': entity_id,
        'property': prop,
        'type': 'scalar',
        'unit': unit,
        'driver': driver_id,
        'samples': {'t': [float(v) for v in driver_v], 'v': [float(v) for v in out_v]},
        'curve': {'keys': [{'t': ri0, 'v': ro0, 'interp': 'linear'}, {'t': ri1, 'v': ro1}]},
        'fit': {'max_err': fit['max_err'], 'rmse': fit['rmse'], 'unit': unit},
        'provenance': {'origin': 'measured', 'method': 'P16 scroll map fit'},
        'from_animation': anim_id,
    })
    return fit
