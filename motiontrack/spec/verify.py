"""Universal check loop: compare source motion against exported/rendered targets per element per frame (P19).

Supports:
  - Spec-to-spec per-frame diff (`diff_specs_per_frame`) for design-vs-build or round-trip checks.
  - Export round-trip verification (`verify_export_roundtrip`) for glTF 2.0, USD ASCII (.usda), and Lottie JSON.
  - Capture-bundle verification (`verify_bundle_pair`) wrapping `motiontrack.web.analyser.score_bundles`.
  - Unified target dispatch (`verify_target`) with graceful `status='skipped'` when an external runtime
    (e.g. Blender, Houdini, Three.js) is not installed on the current machine.
"""
import os
import shutil
import tempfile

import numpy as np

from .curves import eval_keys
from .io import arr

_WIDTH = {
    'scalar': 1,
    'vec2': 2,
    'vec3': 3,
    'vec4': 4,
    'quat': 4,
    'color': 4,
}

_EXTERNAL_RUNTIMES = {
    'blender': 'blender',
    'houdini': 'hython',
    'threejs': 'node',
}


def available_targets():
    """Return a dict mapping each check-loop target name to its availability info."""
    out = {
        'gltf': {'available': True, 'mode': 'export_roundtrip', 'reason': 'built-in exporter/importer'},
        'usd': {'available': True, 'mode': 'export_roundtrip', 'reason': 'built-in exporter/importer'},
        'lottie': {'available': True, 'mode': 'export_roundtrip', 'reason': 'built-in exporter/importer'},
        'spec': {'available': True, 'mode': 'spec_diff', 'reason': 'built-in per-frame evaluator'},
        'bundle': {'available': True, 'mode': 'bundle_diff', 'reason': 'wraps web.analyser.score_bundles'},
    }
    for name, binary in _EXTERNAL_RUNTIMES.items():
        path = shutil.which(binary)
        out[name] = {
            'available': bool(path),
            'mode': 'external_runtime',
            'binary': path,
            'reason': f'found {path}' if path else f'{binary} not found on PATH',
        }
    return out


def _doc_fps(doc):
    rate = doc.get('clock', {}).get('rate', {'num': 24, 'den': 1})
    num = float(rate.get('num', 24))
    den = float(rate.get('den', 1)) or 1.0
    return num / den if num > 0 else 24.0


def _channel_time_bounds(ch):
    s = ch.get('samples')
    if isinstance(s, dict) and 't' in s:
        t = arr(s['t'])
        if len(t) >= 1:
            return float(t[0]), float(t[-1])
    cv = ch.get('curve')
    if isinstance(cv, dict) and cv.get('keys'):
        keys = cv['keys']
        return float(keys[0]['t']), float(keys[-1]['t'])
    return None


def _eval_array(ch, ts):
    """Samples of an `array` channel (such as a motion field) at `ts`, linear in between -> (len(ts), values)."""
    st = arr(ch['samples']['t'])
    sv = arr(ch['samples']['v']).reshape(len(st), -1)
    if len(st) == 1:
        return np.repeat(sv, len(ts), axis=0)
    i = np.clip(np.searchsorted(st, ts, side='right') - 1, 0, len(st) - 2)
    u = np.clip((ts - st[i]) / np.maximum(st[i + 1] - st[i], 1e-12), 0, 1)[:, None]
    # at a sample itself the neighbour must not count: it may be missing (nan) where this one is not
    return np.where(u < 1e-9, sv[i], np.where(u > 1 - 1e-9, sv[i + 1], (1 - u) * sv[i] + u * sv[i + 1]))


def _eval_channel(ch, ts, tokens=None):
    """Evaluate a MotionK channel at timestamps `ts` -> shape (len(ts), width)."""
    ctype = ch.get('type', 'scalar')
    w = _WIDTH.get(ctype, 1)
    ts = np.asarray(ts, dtype=np.float64)

    cv = ch.get('curve')
    if isinstance(cv, dict) and cv.get('keys'):
        y = np.asarray(eval_keys(cv['keys'], ts, ctype, tokens), dtype=np.float64)
        return y.reshape(len(ts), w)

    s = ch.get('samples')
    if isinstance(s, dict) and 't' in s and 'v' in s:
        st = arr(s['t'])
        sv = arr(s['v'])
        if len(st) == 0:
            return np.full((len(ts), w), np.nan, dtype=np.float64)
        sv = sv.reshape(len(st), w)
        if len(st) == 1:
            return np.repeat(sv, len(ts), axis=0)
        out = np.empty((len(ts), w), dtype=np.float64)
        for j in range(w):
            col = sv[:, j]
            ok = np.isfinite(col)
            if ok.sum() == 0:
                out[:, j] = np.nan
            elif ok.sum() == 1:
                out[:, j] = col[ok][0]
            else:
                out[:, j] = np.interp(ts, st[ok], col[ok])
        if ctype == 'quat':
            norms = np.linalg.norm(out, axis=1, keepdims=True)
            valid = (norms[:, 0] > 1e-12) & np.isfinite(norms[:, 0])
            out[valid] = out[valid] / norms[valid]
        return out

    return np.full((len(ts), w), np.nan, dtype=np.float64)


def _quat_angle_deg(qa, qb):
    """Element-wise shortest angular distance in degrees between quaternions (N, 4)."""
    dots = np.sum(qa * qb, axis=1)
    dots = np.clip(np.abs(dots), 0.0, 1.0)
    return np.degrees(2.0 * np.arccos(dots))


def diff_specs_per_frame(ref_doc, test_doc, *, fps=None, tol=1e-3, quat_deg_tol=0.3, max_frames=2000):
    """Compare two MotionK spec documents per element and per frame on a shared time grid.

    Returns a unified check-loop report dictionary with `per_channel`, `per_element`, and `summary`.
    """
    eff_fps = float(fps) if fps is not None else _doc_fps(ref_doc)
    dt = 1.0 / eff_fps if eff_fps > 0 else (1.0 / 24.0)

    chs_a = {c['id']: c for c in ref_doc.get('channels', ())}
    chs_b = {c['id']: c for c in test_doc.get('channels', ())}
    shared_ids = sorted(set(chs_a) & set(chs_b))

    per_channel = {}
    per_element_acc = {}

    for cid in shared_ids:
        ca, cb = chs_a[cid], chs_b[cid]
        ba = _channel_time_bounds(ca)
        bb = _channel_time_bounds(cb)
        if ba is None or bb is None:
            continue
        t0 = max(ba[0], bb[0])
        t1 = min(ba[1], bb[1])
        if t1 < t0 - 1e-9:
            continue

        if t1 - t0 < 1e-9:
            ts = np.array([t0], dtype=np.float64)
        else:
            n_frames = int(np.floor((t1 - t0) / dt + 1e-6)) + 1
            n_frames = max(2, min(n_frames, max_frames))
            ts = np.linspace(t0, t1, n_frames)

        ctype = ca.get('type', 'scalar')
        if ctype == 'array' and cb.get('type') == 'array' and 'samples' in ca and 'samples' in cb:
            ya, yb = _eval_array(ca, ts), _eval_array(cb, ts)
        else:
            ya = _eval_channel(ca, ts, ref_doc.get('tokens'))
            yb = _eval_channel(cb, ts, test_doc.get('tokens'))

        if ctype == 'array':
            wrong = 1e30                                         # stands for "cannot match"; finite, so it is not skipped
            if ya.shape != yb.shape:
                ya, yb = np.zeros((len(ts), 1)), np.full((len(ts), 1), wrong)
            else:                                                # a value missing in both agrees, in only one it does not
                gone_a, gone_b = np.isnan(ya), np.isnan(yb)
                ya, yb = np.where(gone_a, 0.0, ya), np.where(gone_a & gone_b, 0.0, np.where(gone_a | gone_b, wrong, yb))
        finite = np.all(np.isfinite(ya), axis=1) & np.all(np.isfinite(yb), axis=1)
        if not finite.any():
            continue

        ya_f = ya[finite]
        yb_f = yb[finite]
        ts_f = ts[finite]
        frame_indices = np.nonzero(finite)[0]

        if ctype == 'quat':
            # Sign-invariant quaternion component diff + geodesic angular error
            signs = np.where(np.sum(ya_f * yb_f, axis=1, keepdims=True) < 0.0, -1.0, 1.0)
            yb_aligned = yb_f * signs
            per_frame_err = np.max(np.abs(ya_f - yb_aligned), axis=1)
            ang_deg = _quat_angle_deg(ya_f, yb_f)
            max_deg = float(ang_deg.max())
            rmse_deg = float(np.sqrt(np.mean(ang_deg ** 2)))
            ch_pass = bool(max_deg <= quat_deg_tol)
        else:
            per_frame_err = np.max(np.abs(ya_f - yb_f), axis=1)
            max_deg = None
            rmse_deg = None
            ch_pass = bool(float(per_frame_err.max()) <= tol)

        worst_idx = int(np.argmax(per_frame_err))
        max_err = float(per_frame_err[worst_idx])
        rmse = float(np.sqrt(np.mean(per_frame_err ** 2)))
        target = ca.get('target', cid.split('.', 1)[0])

        entry = {
            'target': target,
            'property': ca.get('property'),
            'type': ctype,
            'frames': int(len(ts_f)),
            'max_err': max_err,
            'rmse': rmse,
            'max_err_frame': int(frame_indices[worst_idx]),
            'worst_time_s': float(ts_f[worst_idx]),
            'pass': ch_pass,
        }
        if max_deg is not None:
            entry['max_angle_deg'] = max_deg
            entry['rmse_angle_deg'] = rmse_deg
        per_channel[cid] = entry

        acc = per_element_acc.setdefault(target, {
            'channels': [], 'frames': 0, 'max_err': 0.0, 'sq_sum': 0.0, 'sq_n': 0,
            'max_err_frame': 0, 'worst_time_s': 0.0, 'all_pass': True,
        })
        acc['channels'].append(cid)
        acc['frames'] = max(acc['frames'], entry['frames'])
        if max_err >= acc['max_err']:
            acc['max_err'] = max_err
            acc['max_err_frame'] = entry['max_err_frame']
            acc['worst_time_s'] = entry['worst_time_s']
        acc['sq_sum'] += float(np.sum(per_frame_err ** 2))
        acc['sq_n'] += len(per_frame_err)
        acc['all_pass'] = acc['all_pass'] and ch_pass

    per_element = {}
    for eid, acc in sorted(per_element_acc.items()):
        per_element[eid] = {
            'channels': acc['channels'],
            'frames': acc['frames'],
            'max_err': acc['max_err'],
            'rmse': float(np.sqrt(acc['sq_sum'] / acc['sq_n'])) if acc['sq_n'] else 0.0,
            'max_err_frame': acc['max_err_frame'],
            'worst_time_s': acc['worst_time_s'],
            'pass': acc['all_pass'],
        }

    failed_channels = [cid for cid, e in per_channel.items() if not e['pass']]
    failed_elements = [eid for eid, e in per_element.items() if not e['pass']]
    all_max_err = max((e['max_err'] for e in per_channel.values()), default=0.0)
    passed = len(per_channel) > 0 and not failed_channels

    return {
        'target': 'spec',
        'status': 'pass' if passed else 'fail',
        'passed': passed,
        'summary': {
            'passed': passed,
            'total_channels': len(per_channel),
            'failed_channels': len(failed_channels),
            'total_elements': len(per_element),
            'failed_elements': len(failed_elements),
            'max_err': float(all_max_err),
            'tolerance': float(tol),
            'quat_deg_tolerance': float(quat_deg_tol),
            'fps': eff_fps,
        },
        'entities_only_in_ref': sorted(set(ref_doc.get('entities', {})) - set(test_doc.get('entities', {}))),
        'entities_only_in_test': sorted(set(test_doc.get('entities', {})) - set(ref_doc.get('entities', {}))),
        'per_element': per_element,
        'per_channel': per_channel,
    }


def verify_export_roundtrip(doc, fmt, *, tol=1e-3, quat_deg_tol=0.3, out_dir=None):
    """Export `doc` to `fmt` ('gltf'|'usd'|'lottie'), re-import it, and diff per element per frame."""
    fmt = fmt.lower()
    if fmt not in ('gltf', 'usd', 'lottie'):
        raise ValueError(f'Unsupported round-trip format: {fmt!r}')

    owns_tmp = out_dir is None
    work_dir = tempfile.mkdtemp(prefix='motionk_verify_') if owns_tmp else os.path.abspath(out_dir)
    os.makedirs(work_dir, exist_ok=True)
    try:
        if fmt == 'gltf':
            from ..export.gltf import export_gltf
            from .importers import from_gltf
            artifact = os.path.join(work_dir, 'verify.gltf')
            export_gltf(doc, artifact, embed_buffer=True)
            reimported = from_gltf(artifact, fps=_doc_fps(doc))
        elif fmt == 'usd':
            from ..export.usd import export_usd
            from .importers import from_usda
            artifact = os.path.join(work_dir, 'verify.usda')
            export_usd(doc, artifact)
            reimported = from_usda(artifact)
        else:
            from ..export.lottie import export_lottie
            from .importers import from_lottie
            artifact = os.path.join(work_dir, 'verify.lottie.json')
            export_lottie(doc, artifact)
            reimported = from_lottie(artifact)

        report = diff_specs_per_frame(doc, reimported, tol=tol, quat_deg_tol=quat_deg_tol)
        report['target'] = fmt
        report['mode'] = 'export_roundtrip'
        report['exported_entities'] = len(reimported.get('entities', {}))
        report['exported_channels'] = len(reimported.get('channels', ()))
        if not owns_tmp:
            report['artifact'] = artifact
        return report
    finally:
        if owns_tmp:
            shutil.rmtree(work_dir, ignore_errors=True)


def verify_bundle_pair(ref_dir, test_dir, *, target_ids=None, px_tol=0.5, opacity_tol=0.05):
    """Compare two Capture Bundles using web.analyser.score_bundles in the unified report format."""
    from ..web.analyser import score_bundles

    scores = score_bundles(ref_dir, test_dir, target_ids=target_ids)
    per_element = {}
    failed_elements = []
    for eid, st in sorted(scores.get('per_element', {}).items()):
        ok = (st['rect_err_max_px'] <= px_tol) and (st['opacity_err_max'] <= opacity_tol)
        per_element[eid] = {
            **st,
            'pass': bool(ok),
        }
        if not ok:
            failed_elements.append(eid)

    passed = (scores['rect_err_max_px'] <= px_tol) and (scores['opacity_err_max'] <= opacity_tol) and not failed_elements
    return {
        'target': 'bundle',
        'mode': 'bundle_diff',
        'status': 'pass' if passed else 'fail',
        'passed': bool(passed),
        'summary': {
            'passed': bool(passed),
            'pixel_mae_mean': scores['pixel_mae_mean'],
            'pixel_mae_max': scores['pixel_mae_max'],
            'pixel_max_diff': scores['pixel_max_diff'],
            'rect_err_median_px': scores['rect_err_median_px'],
            'rect_err_max_px': scores['rect_err_max_px'],
            'opacity_err_max': scores['opacity_err_max'],
            'total_elements': len(per_element),
            'failed_elements': len(failed_elements),
            'px_tolerance': float(px_tol),
            'opacity_tolerance': float(opacity_tol),
        },
        'per_element': per_element,
    }


def verify_target(target, ref, test=None, **kwargs):
    """Unified P19 entry point. Returns a dict with `target`, `status` ('pass'|'fail'|'skipped'), and metrics."""
    t = target.lower()
    if t in ('gltf', 'usd', 'lottie'):
        return verify_export_roundtrip(ref, t, **kwargs)
    if t == 'spec':
        if test is None:
            raise ValueError("verify_target('spec', ref, test) requires a test spec document")
        return diff_specs_per_frame(ref, test, **kwargs)
    if t == 'bundle':
        if test is None:
            raise ValueError("verify_target('bundle', ref_dir, test_dir) requires two bundle paths")
        return verify_bundle_pair(ref, test, **kwargs)
    if t in _EXTERNAL_RUNTIMES:
        info = available_targets()[t]
        return {
            'target': t,
            'mode': 'external_runtime',
            'status': 'skipped',
            'passed': None,
            'reason': (
                f'External runtime {t!r} adapter is registered but requires '
                f'interactive/render verification ({info["reason"]}).'
            ),
            'available': info['available'],
        }
    raise ValueError(f'Unknown verification target: {target!r}')
