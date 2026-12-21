"""MotionK style library, retargeting, retiming, blending, and generation (P18).

Supports the three core workflows in docs/VISION.md:
  - Replicate:    `retime_spec`, `retarget_spec` (move exact motion onto new targets/sizes)
  - Inspired by:  `extract_style` + `generate_from_style` (apply a reference's feel to new content)
  - Original:     `blend_styles` + `generate_from_style` (synthesize new motion from blended tokens)
"""
import copy
import re

import numpy as np

from .analysis import extract_tokens
from .io import arr, new_doc

_BEZ_RE = re.compile(r'cubic-bezier\(\s*([-\d.e]+)\s*,\s*([-\d.e]+)\s*,\s*([-\d.e]+)\s*,\s*([-\d.e]+)\s*\)')


def _easing_to_bezier(easing):
    """Represent any spec easing as a 4-tuple cubic-bezier (x1, y1, x2, y2)."""
    if not isinstance(easing, dict):
        return (0.0, 0.0, 1.0, 1.0)
    et = easing.get('type')
    if et == 'cubic-bezier' and 'p' in easing:
        return tuple(float(v) for v in easing['p'][:4])
    if et == 'named':
        ap = easing.get('approx')
        if isinstance(ap, dict) and ap.get('type') == 'cubic-bezier' and 'p' in ap:
            return tuple(float(v) for v in ap['p'][:4])
        m = _BEZ_RE.search(easing.get('css', '') or '')
        if m:
            return tuple(float(g) for g in m.groups())
        name = (easing.get('name') or '').lower()
        presets = {
            'power1.out': (0.25, 0.46, 0.45, 0.94),
            'power1.in': (0.55, 0.085, 0.68, 0.53),
            'power1.inout': (0.455, 0.03, 0.515, 0.955),
            'power2.out': (0.215, 0.61, 0.355, 1.0),
            'power2.in': (0.55, 0.055, 0.675, 0.19),
            'power2.inout': (0.645, 0.045, 0.355, 1.0),
            'power3.out': (0.165, 0.84, 0.44, 1.0),
            'expo.out': (0.19, 1.0, 0.22, 1.0),
        }
        if name in presets:
            return presets[name]
    return (0.0, 0.0, 1.0, 1.0)


def extract_style(doc, name='untitled'):
    """Extract a size-independent style profile from a MotionK spec v1 document."""
    tokens = extract_tokens(doc)
    vp = (doc.get('spaces') or {}).get('viewport') or {}
    vp_h = float(vp.get('height', 900.0)) or 900.0

    # Primary duration & stagger step
    dur_ms = float(tokens['durations_ms'][0]) if tokens['durations_ms'] else 400.0
    stagger_ms = float(tokens['stagger_steps_ms'][0]) if tokens['stagger_steps_ms'] else 80.0

    # Collect cubic-bezier approximation of primary easing
    bez = (0.215, 0.61, 0.355, 1.0)
    easing_name = tokens['easings'][0] if tokens['easings'] else 'power2.out'
    for anim in doc.get('animations', {}).values():
        if isinstance(anim.get('easing'), dict):
            bez = _easing_to_bezier(anim['easing'])
            break
    else:
        for ch in doc.get('channels', ()):
            cv = ch.get('curve') or {}
            keys = cv.get('keys') or []
            if keys and isinstance(keys[0].get('easing'), dict):
                bez = _easing_to_bezier(keys[0]['easing'])
                break

    # Size-independent vertical displacement (fraction of viewport height)
    dy_fracs = []
    for ch in doc.get('channels', ()):
        if ch.get('property') == 'translation.y' and ch.get('unit') == 'px':
            cv = ch.get('curve') or {}
            keys = cv.get('keys') or []
            if len(keys) >= 2:
                dy_fracs.append(abs(float(keys[-1]['v']) - float(keys[0]['v'])) / vp_h)
    move_y_frac = float(np.median(dy_fracs)) if dy_fracs else 0.04

    return {
        'name': str(name),
        'duration_ms': dur_ms,
        'stagger_ms': stagger_ms,
        'easing_name': easing_name,
        'bezier': [float(v) for v in bez],
        'move_y_frac': move_y_frac,
        'opacity_from': 0.0,
        'opacity_to': 1.0,
    }


def blend_styles(style_a, style_b, alpha=0.5, name=None):
    """Linearly blend two style profiles (`alpha=0` -> style_a, `alpha=1` -> style_b)."""
    a = float(np.clip(alpha, 0.0, 1.0))
    b = 1.0 - a
    bez = [b * float(x) + a * float(y) for x, y in zip(style_a['bezier'], style_b['bezier'])]
    return {
        'name': name or f'{style_a["name"]}_x_{style_b["name"]}',
        'duration_ms': b * float(style_a['duration_ms']) + a * float(style_b['duration_ms']),
        'stagger_ms': b * float(style_a['stagger_ms']) + a * float(style_b['stagger_ms']),
        'easing_name': 'cubic-bezier',
        'bezier': bez,
        'move_y_frac': b * float(style_a['move_y_frac']) + a * float(style_b['move_y_frac']),
        'opacity_from': b * float(style_a.get('opacity_from', 0.0)) + a * float(style_b.get('opacity_from', 0.0)),
        'opacity_to': b * float(style_a.get('opacity_to', 1.0)) + a * float(style_b.get('opacity_to', 1.0)),
    }


def retime_spec(doc, speed=1.0):
    """Return a copy of `doc` retimed by `speed` (> 1 = faster, < 1 = slower)."""
    speed = float(speed)
    if speed <= 0.0:
        raise ValueError('speed must be > 0')
    out = copy.deepcopy(doc)
    k = 1.0 / speed
    if 'duration' in out.get('clock', {}):
        out['clock']['duration'] = float(out['clock']['duration']) * k
    for ch in out.get('channels', ()):
        if ch.get('driver', 'time') != 'time':
            continue
        s = ch.get('samples')
        if isinstance(s, dict) and 't' in s:
            s['t'] = (arr(s['t']) * k).tolist()
        cv = ch.get('curve')
        if isinstance(cv, dict) and cv.get('keys'):
            for key in cv['keys']:
                key['t'] = float(key['t']) * k
                if 'out' in key and isinstance(key['out'], list):
                    key['out'][0] = float(key['out'][0]) * k
                if 'in' in key and isinstance(key['in'], list):
                    key['in'][0] = float(key['in'][0]) * k
    for anim in out.get('animations', {}).values():
        for field in ('delay', 'duration', 'each'):
            if field in anim:
                anim[field] = float(anim[field]) * k
    return out


_SPATIAL_PROPS = {'translation', 'translation.x', 'translation.y', 'layout.x', 'layout.y'}


def retarget_spec(doc, target_map=None, scale=1.0):
    """Return a copy of `doc` with entity IDs remapped via `target_map` and spatial motion scaled by `scale`."""
    target_map = dict(target_map or {})
    scale = float(scale)
    out = copy.deepcopy(doc)

    # Remap entities
    new_ents = {}
    for eid, ent in out.get('entities', {}).items():
        new_id = target_map.get(eid, eid)
        ent = dict(ent)
        if 'name' in ent and ent['name'] == eid:
            ent['name'] = new_id
        if ent.get('parent') in target_map:
            ent['parent'] = target_map[ent['parent']]
        if ent.get('space') in target_map:
            ent['space'] = target_map[ent['space']]
        if 'rest' in ent and isinstance(ent['rest'], dict):
            ent['rest'] = {
                k: (float(v) * scale if k in _SPATIAL_PROPS else v)
                for k, v in ent['rest'].items()
            }
        new_ents[new_id] = ent
    out['entities'] = new_ents

    # Remap and scale channels
    for ch in out.get('channels', ()):
        old_tgt = ch.get('target')
        new_tgt = target_map.get(old_tgt, old_tgt)
        ch['target'] = new_tgt
        if old_tgt in target_map and ch.get('id', '').startswith(old_tgt):
            ch['id'] = new_tgt + ch['id'][len(old_tgt):]
        if ch.get('property') in _SPATIAL_PROPS and abs(scale - 1.0) > 1e-12:
            s = ch.get('samples')
            if isinstance(s, dict) and 'v' in s:
                s['v'] = (arr(s['v']) * scale).tolist()
            cv = ch.get('curve')
            if isinstance(cv, dict) and cv.get('keys'):
                for key in cv['keys']:
                    v = key['v']
                    key['v'] = [float(x) * scale for x in v] if isinstance(v, list) else float(v) * scale
                    if 'out' in key and isinstance(key['out'], list) and len(key['out']) > 1:
                        key['out'][1] = float(key['out'][1]) * scale
                    if 'in' in key and isinstance(key['in'], list) and len(key['in']) > 1:
                        key['in'][1] = float(key['in'][1]) * scale

    # Remap animations
    for anim in out.get('animations', {}).values():
        if 'target' in anim:
            anim['target'] = target_map.get(anim['target'], anim['target'])
        if 'targets' in anim:
            anim['targets'] = [target_map.get(t, t) for t in anim['targets']]
        if 'props' in anim and isinstance(anim['props'], dict) and abs(scale - 1.0) > 1e-12:
            for prop, ft in anim['props'].items():
                if prop in _SPATIAL_PROPS and isinstance(ft, dict):
                    if 'from' in ft:
                        ft['from'] = float(ft['from']) * scale
                    if 'to' in ft:
                        ft['to'] = float(ft['to']) * scale

    return out


def generate_from_style(style, targets, pattern='fade-up-reveal', viewport=(1440, 900), fps=60, delay_ms=0.0):
    """Generate a valid MotionK spec v1 document applying `style` onto `targets`."""
    vw, vh = float(viewport[0]), float(viewport[1])
    dur_s = max(float(style['duration_ms']) / 1000.0, 0.05)
    each_s = max(float(style.get('stagger_ms', 80.0)) / 1000.0, 0.0)
    delay0_s = float(delay_ms) / 1000.0
    bez = [float(v) for v in style.get('bezier', [0.215, 0.61, 0.355, 1.0])]
    easing_obj = {
        'type': 'cubic-bezier',
        'p': bez,
        'css': f'cubic-bezier({bez[0]:.3f}, {bez[1]:.3f}, {bez[2]:.3f}, {bez[3]:.3f})',
        'gsap': style.get('easing_name', 'power2.out'),
        'motionk_name': 'cubic-bezier',
    }
    dy_px = float(style.get('move_y_frac', 0.04)) * vh
    if pattern == 'fade-down-reveal':
        y_from, y_to = -dy_px, 0.0
    else:
        y_from, y_to = dy_px, 0.0
    op_from = float(style.get('opacity_from', 0.0))
    op_to = float(style.get('opacity_to', 1.0))

    total_dur = delay0_s + max(0, len(targets) - 1) * each_s + dur_s
    doc = new_doc(
        generator=f'MotionK style:{style.get("name", "custom")}',
        rate=fps,
        source={'kind': 'authored'},
    )
    doc['clock']['duration'] = total_dur
    doc['spaces'] = {'viewport': {'kind': 'screen', 'width': vw, 'height': vh, 'device_pixel_ratio': 1.0}}

    doc['entities'] = {
        t: {'kind': 'layer2d', 'space': 'viewport', 'ref': {'selector': t}}
        for t in targets
    }
    doc['animations'] = {}
    doc['channels'] = []

    if len(targets) > 1 and each_s > 0:
        aid = 'stagger0'
        doc['animations'][aid] = {
            'type': 'stagger',
            'targets': list(targets),
            'each': each_s,
            'from': 'start',
            'delay': delay0_s,
            'duration': dur_s,
            'props': {
                'translation.y': {'from': y_from, 'to': y_to},
                'opacity': {'from': op_from, 'to': op_to},
            },
            'easing': easing_obj,
            'provenance': {'origin': 'authored', 'method': 'P18 generate_from_style'},
        }
    else:
        aid = None

    for i, t in enumerate(targets):
        t0 = delay0_s + i * each_s
        t1 = t0 + dur_s
        if pattern in ('fade-up-reveal', 'fade-down-reveal', 'slide'):
            ch_y = {
                'id': f'{t}|translation.y', 'target': t, 'property': 'translation.y',
                'type': 'scalar', 'unit': 'px',
                'curve': {'keys': [{'t': t0, 'v': y_from, 'interp': 'easing', 'easing': copy.deepcopy(easing_obj)},
                                   {'t': t1, 'v': y_to}]},
                'provenance': {'origin': 'authored', 'method': 'P18 generate_from_style'},
            }
            if aid:
                ch_y['from_animation'] = aid
            doc['channels'].append(ch_y)
        if pattern in ('fade-up-reveal', 'fade-down-reveal', 'fade-in'):
            ch_o = {
                'id': f'{t}|opacity', 'target': t, 'property': 'opacity',
                'type': 'scalar', 'unit': '1',
                'curve': {'keys': [{'t': t0, 'v': op_from, 'interp': 'easing', 'easing': copy.deepcopy(easing_obj)},
                                   {'t': t1, 'v': op_to}]},
                'provenance': {'origin': 'authored', 'method': 'P18 generate_from_style'},
            }
            if aid:
                ch_o['from_animation'] = aid
            doc['channels'].append(ch_o)

    return doc
