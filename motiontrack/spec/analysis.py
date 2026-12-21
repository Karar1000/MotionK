"""MotionK spec v1 analysis: tokens, named patterns, quality checks, and spec comparison (P17)."""
from collections import Counter

import numpy as np

from .curves import eval_keys
from .io import arr


def _easing_label(easing):
    if not isinstance(easing, dict):
        return None
    et = easing.get('type')
    if et == 'linear':
        return 'linear'
    if et == 'named':
        return easing.get('name') or easing.get('motionk_name') or 'named'
    if et == 'cubic-bezier':
        p = easing.get('p') or []
        return f'cubic-bezier({", ".join(f"{float(v):.3g}" for v in p)})'
    return et


def _channel_duration_and_delta(ch):
    """Return (duration_ms, delta_mag, easing_label) for a channel."""
    cv = ch.get('curve')
    if isinstance(cv, dict) and len(cv.get('keys', ())) >= 2:
        k0, k1 = cv['keys'][0], cv['keys'][-1]
        dur_ms = (float(k1['t']) - float(k0['t'])) * 1000.0
        v0 = np.asarray(k0['v'], dtype=np.float64)
        v1 = np.asarray(k1['v'], dtype=np.float64)
        delta = float(np.linalg.norm(v1 - v0))
        return dur_ms, delta, _easing_label(k0.get('easing'))

    s = ch.get('samples')
    if isinstance(s, dict) and 't' in s and 'v' in s:
        t = arr(s['t'])
        v = arr(s['v'])
        if len(t) >= 2:
            dur_ms = (float(t[-1]) - float(t[0])) * 1000.0
            vf = v[np.isfinite(v)]
            delta = float(vf.max() - vf.min()) if len(vf) else 0.0
            return dur_ms, delta, None
    return 0.0, 0.0, None


def extract_tokens(doc):
    """Extract motion tokens (durations, easings, stagger steps, clock rate) from a spec doc."""
    rate = doc['clock']['rate']
    fps = float(rate['num']) / float(rate['den'])

    durations = Counter()
    easings = Counter()
    staggers = Counter()

    for anim in doc.get('animations', {}).values():
        if 'duration' in anim:
            durations[round(float(anim['duration']) * 1000.0, 1)] += 1
        lbl = _easing_label(anim.get('easing'))
        if lbl:
            easings[lbl] += 1
        if anim.get('type') == 'stagger' and 'each' in anim:
            staggers[round(float(anim['each']) * 1000.0, 1)] += 1

    # Also gather from channel curves not already covered by animations
    for ch in doc.get('channels', ()):
        if ch.get('from_animation'):
            continue
        dur_ms, delta, lbl = _channel_duration_and_delta(ch)
        if dur_ms > 0 and delta > 1e-6:
            durations[round(dur_ms, 1)] += 1
        if lbl:
            easings[lbl] += 1

    return {
        'fps': fps,
        'duration_ms': float(doc['clock'].get('duration', 0.0)) * 1000.0,
        'durations_ms': [d for d, _ in durations.most_common()],
        'duration_counts': dict(durations.most_common()),
        'easings': [e for e, _ in easings.most_common()],
        'easing_counts': dict(easings.most_common()),
        'stagger_steps_ms': [s for s, _ in staggers.most_common()],
    }


def detect_patterns(doc):
    """Detect named motion patterns across 2D layers, 3D objects, and cameras."""
    patterns = []
    by_target = {}
    for ch in doc.get('channels', ()):
        by_target.setdefault(ch.get('target'), {})[ch.get('property')] = ch

    for aid, anim in doc.get('animations', {}).items():
        if anim.get('type') == 'stagger':
            patterns.append({
                'pattern': 'staggered-group',
                'targets': list(anim.get('targets', ())),
                'each_ms': round(float(anim.get('each', 0.0)) * 1000.0, 1),
                'easing': _easing_label(anim.get('easing')),
            })

    for name, ent in doc.get('entities', {}).items():
        kind = ent.get('kind')
        ch_map = by_target.get(name, {})
        if kind == 'layer2d':
            has_fade_in = False
            has_fade_out = False
            dy = 0.0
            dx = 0.0
            if 'opacity' in ch_map:
                _, _, _ = _channel_duration_and_delta(ch_map['opacity'])
                cv = ch_map['opacity'].get('curve')
                if cv and len(cv.get('keys', ())) >= 2:
                    v0, v1 = float(cv['keys'][0]['v']), float(cv['keys'][-1]['v'])
                    has_fade_in = v1 > v0 + 0.05
                    has_fade_out = v1 < v0 - 0.05
            if 'translation.y' in ch_map:
                cv = ch_map['translation.y'].get('curve')
                if cv and len(cv.get('keys', ())) >= 2:
                    dy = float(cv['keys'][-1]['v']) - float(cv['keys'][0]['v'])
            if 'translation.x' in ch_map:
                cv = ch_map['translation.x'].get('curve')
                if cv and len(cv.get('keys', ())) >= 2:
                    dx = float(cv['keys'][-1]['v']) - float(cv['keys'][0]['v'])
            if has_fade_in and dy < -4.0:
                patterns.append({'pattern': 'fade-up-reveal', 'targets': [name]})
            elif has_fade_in and dy > 4.0:
                patterns.append({'pattern': 'fade-down-reveal', 'targets': [name]})
            elif has_fade_in:
                patterns.append({'pattern': 'fade-in', 'targets': [name]})
            elif has_fade_out:
                patterns.append({'pattern': 'fade-out', 'targets': [name]})
            elif abs(dx) > 4.0 or abs(dy) > 4.0:
                patterns.append({'pattern': 'slide', 'targets': [name]})
            if 'scale.x' in ch_map or 'scale.y' in ch_map:
                patterns.append({'pattern': 'scale', 'targets': [name]})
        elif kind == 'object3d':
            _, tr_d, _ = _channel_duration_and_delta(ch_map.get('translation', {}))
            _, rot_d, _ = _channel_duration_and_delta(ch_map.get('rotation', {}))
            if tr_d > 1e-4 or rot_d > 1e-4:
                patterns.append({'pattern': 'rigid-3d-motion', 'targets': [name]})
        elif kind == 'camera':
            _, tr_d, _ = _channel_duration_and_delta(ch_map.get('translation', {}))
            _, rot_d, _ = _channel_duration_and_delta(ch_map.get('rotation', {}))
            label = 'moving-camera' if (tr_d > 1e-4 or rot_d > 1e-4) else 'static-camera'
            patterns.append({'pattern': label, 'targets': [name]})

    return patterns


def quality_checks(doc):
    """Run measurable motion quality and accessibility critique checks."""
    issues = []
    tokens = extract_tokens(doc)

    # 1. Check linear easing on spatial motion
    spatial_props = {'translation.x', 'translation.y', 'translation', 'layout.x', 'layout.y'}
    for ch in doc.get('channels', ()):
        cid = ch.get('id', '?')
        prop = ch.get('property', '')
        dur_ms, delta, lbl = _channel_duration_and_delta(ch)

        if prop in spatial_props and lbl == 'linear' and delta > 10.0:
            issues.append({
                'severity': 'warn',
                'code': 'linear_spatial_easing',
                'target': cid,
                'message': f'{cid} moves {delta:.1f} {ch.get("unit", "")} with linear easing; consider ease-out/in-out.',
            })

        # 2. Accessibility: large screen motion should offer prefers-reduced-motion fallback
        if prop in ('translation.x', 'translation.y') and ch.get('unit') == 'px' and delta >= 150.0:
            issues.append({
                'severity': 'info',
                'code': 'reduced_motion_check',
                'target': cid,
                'message': f'{cid} translates {delta:.0f} px; provide a prefers-reduced-motion fallback.',
            })

        # 3. Very fast or very slow UI durations
        if ch.get('type') == 'scalar' and prop not in ('layout.x', 'layout.y') and dur_ms > 0:
            if dur_ms < 80.0:
                issues.append({
                    'severity': 'warn',
                    'code': 'duration_too_fast',
                    'target': cid,
                    'message': f'{cid} duration {dur_ms:.0f} ms is below 80 ms and may feel abrupt.',
                })
            elif dur_ms > 1500.0 and doc['entities'].get(ch.get('target'), {}).get('kind') == 'layer2d':
                issues.append({
                    'severity': 'warn',
                    'code': 'duration_too_slow',
                    'target': cid,
                    'message': f'{cid} duration {dur_ms:.0f} ms exceeds 1500 ms for a 2D UI layer.',
                })

        # 4. Missing samples (NaN gaps)
        s = ch.get('samples')
        if isinstance(s, dict) and 'v' in s:
            v = arr(s['v'])
            n_nan = int(np.isnan(v).sum())
            if n_nan > 0:
                issues.append({
                    'severity': 'info',
                    'code': 'missing_samples',
                    'target': cid,
                    'message': f'{cid} has {n_nan} missing sample value(s).',
                })

    # 5. Consistency across durations
    if len(tokens['durations_ms']) >= 4:
        issues.append({
            'severity': 'info',
            'code': 'many_distinct_durations',
            'target': 'document',
            'message': f'Document uses {len(tokens["durations_ms"])} distinct durations; consolidating improves rhythm.',
        })

    return issues


def describe_motion(doc):
    """Build a structured motion summary report for humans and AI agents (P17 / P20)."""
    tokens = extract_tokens(doc)
    patterns = detect_patterns(doc)
    issues = quality_checks(doc)
    n_ents = len(doc.get('entities', {}))
    n_chs = len(doc.get('channels', ()))
    summary = (
        f'{n_ents} entities, {n_chs} channels, {tokens["duration_ms"]:.0f} ms @ {tokens["fps"]:.3g} fps; '
        f'easings: {", ".join(tokens["easings"]) or "sampled"}; '
        f'{len(patterns)} pattern(s), {len(issues)} quality note(s).'
    )
    return {
        'summary': summary,
        'entities': n_ents,
        'channels': n_chs,
        'tokens': tokens,
        'patterns': patterns,
        'quality': issues,
    }


def compare_specs(doc_a, doc_b):
    """Compare two MotionK spec v1 documents across shared channels."""
    chs_a = {c['id']: c for c in doc_a.get('channels', ())}
    chs_b = {c['id']: c for c in doc_b.get('channels', ())}
    shared = sorted(set(chs_a) & set(chs_b))

    channel_diffs = {}
    for cid in shared:
        ca, cb = chs_a[cid], chs_b[cid]
        sa, sb = ca.get('samples'), cb.get('samples')
        if isinstance(sa, dict) and isinstance(sb, dict) and 't' in sa and 't' in sb:
            ta, va = arr(sa['t']), arr(sa['v'])
            tb, vb = arr(sb['t']), arr(sb['v'])
            if len(ta) == len(tb) and len(va) == len(vb):
                d = np.abs(va - vb)
                ok = np.isfinite(d)
                channel_diffs[cid] = {
                    'max_err': float(d[ok].max()) if ok.any() else 0.0,
                    'rmse': float(np.sqrt(np.mean(d[ok] ** 2))) if ok.any() else 0.0,
                }
                continue
        cva, cvb = ca.get('curve'), cb.get('curve')
        if isinstance(cva, dict) and isinstance(cvb, dict) and cva.get('keys') and cvb.get('keys'):
            t0 = max(float(cva['keys'][0]['t']), float(cvb['keys'][0]['t']))
            t1 = min(float(cva['keys'][-1]['t']), float(cvb['keys'][-1]['t']))
            if t1 > t0:
                ts = np.linspace(t0, t1, 25)
                ya = eval_keys(cva['keys'], ts, ca['type'], doc_a.get('tokens'))
                yb = eval_keys(cvb['keys'], ts, cb['type'], doc_b.get('tokens'))
                d = np.abs(ya - yb)
                channel_diffs[cid] = {
                    'max_err': float(d.max()),
                    'rmse': float(np.sqrt(np.mean(d ** 2))),
                }

    return {
        'entities_only_in_a': sorted(set(doc_a.get('entities', {})) - set(doc_b.get('entities', {}))),
        'entities_only_in_b': sorted(set(doc_b.get('entities', {})) - set(doc_a.get('entities', {}))),
        'shared_channels': len(shared),
        'channel_diffs': channel_diffs,
        'tokens_a': extract_tokens(doc_a),
        'tokens_b': extract_tokens(doc_b),
    }
