"""Export MotionK spec v1 2D layer animations to Lottie JSON (P14).

Produces a valid Bodymovin / Lottie 5.7.4 JSON containing shape layers for each `layer2d` entity:
  - `o` (opacity, 0..100)
  - `r` (rotation, degrees)
  - `p` (position [x, y, 0], px)
  - `s` (scale [sx*100, sy*100, 100])
  - Exact cubic-bezier `o`/`i` easing handles when a curve key uses `easing` / `cubic-bezier`

Zero external dependencies beyond numpy.
"""
import json
import os
import re

import numpy as np

from ..spec.io import arr

_BEZ_RE = re.compile(r'cubic-bezier\(\s*([-\d.e]+)\s*,\s*([-\d.e]+)\s*,\s*([-\d.e]+)\s*,\s*([-\d.e]+)\s*\)')


def _bezier_handles(easing):
    """Return (x1, y1, x2, y2) for a spec easing object."""
    if not isinstance(easing, dict):
        return (0.0, 0.0, 1.0, 1.0)
    et = easing.get('type')
    if et == 'cubic-bezier' and 'p' in easing:
        p = easing['p']
        return (float(p[0]), float(p[1]), float(p[2]), float(p[3]))
    if et == 'named':
        ap = easing.get('approx')
        if isinstance(ap, dict) and ap.get('type') == 'cubic-bezier' and 'p' in ap:
            p = ap['p']
            return (float(p[0]), float(p[1]), float(p[2]), float(p[3]))
        css = easing.get('css', '')
        m = _BEZ_RE.search(css or '')
        if m:
            return tuple(float(g) for g in m.groups())
    return (0.0, 0.0, 1.0, 1.0)


def _scalar_prop(ch, fps, scale=1.0, rest=0.0):
    """Convert a scalar spec channel into a Lottie animated property dict (`a`, `k`)."""
    if ch is None:
        return {'a': 0, 'k': float(rest * scale)}

    cv = ch.get('curve')
    if isinstance(cv, dict) and len(cv.get('keys', ())) >= 2:
        keys = cv['keys']
        kfs = []
        for idx in range(len(keys)):
            k0 = keys[idx]
            t_frame = float(k0['t']) * fps
            val = float(k0['v']) * scale
            if idx < len(keys) - 1:
                k1 = keys[idx + 1]
                x1, y1, x2, y2 = _bezier_handles(k0.get('easing'))
                kf = {
                    't': round(t_frame, 4),
                    's': [round(val, 5)],
                    'o': {'x': [round(x1, 4)], 'y': [round(y1, 4)]},
                    'i': {'x': [round(x2, 4)], 'y': [round(y2, 4)]},
                }
            else:
                kf = {'t': round(t_frame, 4), 's': [round(val, 5)]}
            kfs.append(kf)
        return {'a': 1, 'k': kfs}

    s = ch.get('samples')
    if isinstance(s, dict) and 't' in s and 'v' in s:
        t = arr(s['t'])
        v = arr(s['v'])
        ok = np.isfinite(t) & np.isfinite(v)
        t, v = t[ok], v[ok]
        if len(t) == 0:
            return {'a': 0, 'k': float(rest * scale)}
        if len(t) == 1 or float(v.max() - v.min()) <= 1e-9:
            return {'a': 0, 'k': float(v[0] * scale)}
        kfs = []
        for idx in range(len(t)):
            kf = {'t': round(float(t[idx]) * fps, 4), 's': [round(float(v[idx]) * scale, 5)]}
            if idx < len(t) - 1:
                kf['o'] = {'x': [0.0], 'y': [0.0]}
                kf['i'] = {'x': [1.0], 'y': [1.0]}
            kfs.append(kf)
        return {'a': 1, 'k': kfs}

    return {'a': 0, 'k': float(rest * scale)}


def _vec2_prop(ch_x, ch_y, fps, base_x=0.0, base_y=0.0, scale=1.0):
    """Combine two scalar channels (x, y) into a 3D Lottie property (`[x, y, 0]` or `[sx, sy, 100]`)."""
    z_val = 100.0 if scale == 100.0 else 0.0
    if ch_x is None and ch_y is None:
        return {'a': 0, 'k': [float(base_x * scale), float(base_y * scale), z_val]}

    px = _scalar_prop(ch_x, fps, scale=scale, rest=base_x)
    py = _scalar_prop(ch_y, fps, scale=scale, rest=base_y)

    if px['a'] == 0 and py['a'] == 0:
        return {'a': 0, 'k': [px['k'], py['k'], z_val]}

    # Merge keyframe times from both channels
    def _eval_lottie_prop(prop, t_f):
        if prop['a'] == 0:
            return prop['k']
        kfs = prop['k']
        if t_f <= kfs[0]['t']:
            return kfs[0]['s'][0]
        if t_f >= kfs[-1]['t']:
            return kfs[-1]['s'][0]
        for a, b in zip(kfs, kfs[1:]):
            if a['t'] <= t_f <= b['t']:
                h = max(b['t'] - a['t'], 1e-9)
                u = (t_f - a['t']) / h
                return a['s'][0] + u * (b['s'][0] - a['s'][0])
        return kfs[-1]['s'][0]

    times = set()
    if px['a'] == 1:
        times.update(k['t'] for k in px['k'])
    if py['a'] == 1:
        times.update(k['t'] for k in py['k'])
    sorted_t = sorted(times)
    # Grab easing handle from the primary animated axis when single-axis
    prim = px if px['a'] == 1 else py
    prim_by_t = {k['t']: k for k in prim['k']}

    kfs = []
    for idx, tf in enumerate(sorted_t):
        vx = _eval_lottie_prop(px, tf)
        vy = _eval_lottie_prop(py, tf)
        kf = {'t': tf, 's': [round(vx, 5), round(vy, 5), z_val]}
        if idx < len(sorted_t) - 1:
            pk = prim_by_t.get(tf)
            if pk and 'o' in pk and 'i' in pk:
                kf['o'] = {'x': pk['o']['x'] * 3, 'y': pk['o']['y'] * 3}
                kf['i'] = {'x': pk['i']['x'] * 3, 'y': pk['i']['y'] * 3}
            else:
                kf['o'] = {'x': [0.0, 0.0, 0.0], 'y': [0.0, 0.0, 0.0]}
                kf['i'] = {'x': [1.0, 1.0, 1.0], 'y': [1.0, 1.0, 1.0]}
        kfs.append(kf)
    return {'a': 1, 'k': kfs}


def to_lottie(doc):
    """Convert a MotionK spec v1 dict (layer2d entities) to a Lottie 5.7.4 dict."""
    rate = doc['clock']['rate']
    fps = float(rate['num']) / float(rate['den'])
    dur = float(doc['clock'].get('duration', 0.0))
    op_frame = max(1.0, round(dur * fps, 4))

    vp = (doc.get('spaces') or {}).get('viewport') or {}
    w = int(round(vp.get('width', 1440)))
    h = int(round(vp.get('height', 900)))

    by_target = {}
    for ch in doc.get('channels', ()):
        by_target.setdefault(ch.get('target'), {})[ch.get('property')] = ch

    layers = []
    ind = 1
    for lid, ent in doc.get('entities', {}).items():
        if ent.get('kind') != 'layer2d':
            continue
        rest = ent.get('rest') or {}
        ch_map = by_target.get(lid, {})

        lw = float(rest.get('layout.width', 100.0))
        lh = float(rest.get('layout.height', 100.0))
        bx = float(rest.get('layout.x', 0.0)) + float(rest.get('translation.x', 0.0)) + lw * 0.5
        by = float(rest.get('layout.y', 0.0)) + float(rest.get('translation.y', 0.0)) + lh * 0.5

        p_prop = _vec2_prop(ch_map.get('translation.x'), ch_map.get('translation.y'), fps,
                            base_x=bx, base_y=by, scale=1.0)
        s_prop = _vec2_prop(ch_map.get('scale.x'), ch_map.get('scale.y'), fps,
                            base_x=float(rest.get('scale.x', 1.0)),
                            base_y=float(rest.get('scale.y', 1.0)), scale=100.0)
        r_prop = _scalar_prop(ch_map.get('rotation'), fps, scale=1.0, rest=float(rest.get('rotation', 0.0)))
        o_prop = _scalar_prop(ch_map.get('opacity'), fps, scale=100.0, rest=float(rest.get('opacity', 1.0)))

        layers.append({
            'ddd': 0,
            'ind': ind,
            'ty': 4,  # shape layer
            'nm': ent.get('name', lid),
            'sr': 1,
            'ks': {
                'o': o_prop,
                'r': r_prop,
                'p': p_prop,
                'a': {'a': 0, 'k': [0, 0, 0]},
                's': s_prop,
            },
            'ao': 0,
            'shapes': [{
                'ty': 'gr',
                'nm': 'Bounds',
                'it': [
                    {'ty': 'rc', 'd': 1, 's': {'a': 0, 'k': [lw, lh]}, 'p': {'a': 0, 'k': [0, 0]}, 'r': {'a': 0, 'k': 0}},
                    {'ty': 'fl', 'c': {'a': 0, 'k': [0.22, 0.74, 0.97, 1]}, 'o': {'a': 0, 'k': 100}},
                    {'ty': 'tr', 'p': {'a': 0, 'k': [0, 0]}, 'a': {'a': 0, 'k': [0, 0]}, 's': {'a': 0, 'k': [100, 100]},
                     'r': {'a': 0, 'k': 0}, 'o': {'a': 0, 'k': 100}},
                ],
            }],
            'ip': 0,
            'op': op_frame,
            'st': 0,
            'bm': 0,
        })
        ind += 1

    if not layers:
        raise ValueError('Lottie holds 2D layers only and this document has no `layer2d` entities; export 3D motion as gltf or usd')

    return {
        'v': '5.7.4',
        'fr': fps,
        'ip': 0,
        'op': op_frame,
        'w': w,
        'h': h,
        'nm': doc.get('asset', {}).get('generator', 'MotionK'),
        'ddd': 0,
        'assets': [],
        'layers': layers,
    }


def export_lottie(doc, path):
    """Write a Lottie JSON file to `path`."""
    path = os.path.abspath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as fh:
        json.dump(to_lottie(doc), fh, indent=2)
    return path
