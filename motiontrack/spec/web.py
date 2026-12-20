"""Website analysis (P7) <-> MotionK spec.

`from_web` keeps every measured property that changes as dense samples (rule 1), adds the fitted tween as an
editable curve with its error measured over *all* samples (rule 3), and records the tween / stagger structure.
Properties that never change go to the entity's `rest` values, so nothing measured is dropped. A channel whose
samples move but that has no simplified form keeps its exact samples and is reported by `coverage`.

`to_program` rebuilds the P7 MotionProgram from a spec document, so the existing GSAP / CSS / replay emitters
produce the same code from the spec as from the analyser directly.
"""
import re
import numpy as np

from .io import new_doc, arr, check_fit
from .curves import eval_keys

# P7 property -> (spec property, type, unit)
PROPS = {
    'tx': ('translation.x', 'scalar', 'px'), 'ty': ('translation.y', 'scalar', 'px'),
    'scaleX': ('scale.x', 'scalar', '1'), 'scaleY': ('scale.y', 'scalar', '1'),
    'rotation': ('rotation', 'scalar', 'deg'), 'opacity': ('opacity', 'scalar', '1'),
    'blur': ('blur', 'scalar', 'px'),
    'x': ('layout.x', 'scalar', 'px'), 'y': ('layout.y', 'scalar', 'px'),
    'width': ('layout.width', 'scalar', 'px'), 'height': ('layout.height', 'scalar', 'px'),
}
BACK = {v[0]: k for k, v in PROPS.items()}
_BEZ = re.compile(r'cubic-bezier\(\s*([-\d.e]+)\s*,\s*([-\d.e]+)\s*,\s*([-\d.e]+)\s*,\s*([-\d.e]+)\s*\)')


def easing_of(tw):
    """P7 tween easing -> spec easing object (keeps the GSAP / CSS strings the emitters use)."""
    keep = {'gsap': tw['gsap_ease'], 'css': tw['css_ease'], 'motionk_name': tw['ease']}
    if tw['ease'] == 'linear':
        return {'type': 'linear', **keep}
    if tw.get('bezier') is not None:
        return {'type': 'cubic-bezier', 'p': [float(v) for v in tw['bezier']], **keep}
    m = _BEZ.search(tw['css_ease'] or '')
    approx = ({'type': 'cubic-bezier', 'p': [float(g) for g in m.groups()]} if m else {'type': 'linear'})
    return {'type': 'named', 'family': 'gsap', 'name': tw['ease'], 'approx': approx, **keep}


def _tween_fields(e):
    """Spec easing object -> the P7 tween's easing fields."""
    return {'ease': e['motionk_name'], 'gsap_ease': e['gsap'], 'css_ease': e['css'],
            'bezier': list(e['p']) if e['type'] == 'cubic-bezier' else None}


def from_web(measured, program, generator='MotionK website analyser', tols=None):
    """P7 `measure_layers` output + `fit_layers` program -> spec document."""
    man = measured['manifest']
    fps = float(program.get('fps') or man['clock']['fps'])
    t = np.asarray(measured['times_ms'], np.float64) / 1000.0
    vp = man.get('viewport', {})
    url = (man.get('source') or {}).get('url') or man.get('url', '')
    doc = new_doc(generator, rate=fps, source={'kind': 'browser', 'uri': url})
    doc['clock']['duration'] = float(t[-1]) if len(t) else 0.0
    w, h = vp.get('css_width', vp.get('width')), vp.get('css_height', vp.get('height'))
    space = {'kind': 'screen', 'device_pixel_ratio': float(vp.get('device_pixel_ratio', 1.0))}
    if w is not None and h is not None:
        space.update(width=float(w), height=float(h))
    doc['spaces'] = {'viewport': space}
    doc['asset']['notes'] = 'frame_count=%d' % int(program.get('frame_count', len(t)))
    tols = tols or {}
    tw_by = {(tw['target'], tw['prop']): tw for tw in program.get('tweens', ())}
    anims, chan_anim = {}, {}
    for i, sg in enumerate(program.get('staggers', ())):
        aid = f'stagger{i}'
        anims[aid] = {'type': 'stagger', 'targets': list(sg['targets']), 'each': sg['stagger_ms'] / 1000.0,
                      'from': 'start', 'delay': sg['delay_ms'] / 1000.0, 'duration': sg['duration_ms'] / 1000.0,
                      'props': {PROPS[sg['prop']][0]: {'from': sg['from'], 'to': sg['to']}},
                      'easing': easing_of(sg), 'provenance': {'origin': 'fitted', 'method': 'P7 stagger detection'},
                      'extensions': {'motionk_web': {'delay_ms': sg['delay_ms'], 'stagger_ms': sg['stagger_ms'],
                                                     'duration_ms': sg['duration_ms']}}}
        for tg in sg['targets']:
            chan_anim[(tg, sg['prop'])] = aid
    groups = {}
    for tw in program.get('tweens', ()):
        if (tw['target'], tw['prop']) in chan_anim:
            continue
        key = (tw['target'], round(tw['delay_ms'], 2), round(tw['duration_ms'], 2), tw['gsap_ease'])
        groups.setdefault(key, []).append(tw)
    for i, ((target, _, _, _), tws) in enumerate(groups.items()):
        aid = f'tween{i}'
        anims[aid] = {'type': 'tween', 'target': target, 'delay': tws[0]['delay_ms'] / 1000.0,
                      'duration': tws[0]['duration_ms'] / 1000.0, 'easing': easing_of(tws[0]),
                      'props': {PROPS[tw['prop']][0]: {'from': tw['from'], 'to': tw['to']} for tw in tws},
                      'provenance': {'origin': 'fitted', 'method': 'P7 easing fit'}}
        for tw in tws:
            chan_anim[(target, tw['prop'])] = aid
    for lid, lay in measured['layers'].items():
        ent = {'kind': 'layer2d', 'space': 'viewport', 'ref': {'selector': lid, 'tag': lay.get('tag', 'div')}}
        rest = {}
        for prop, vals in lay['props'].items():
            if prop not in PROPS:
                continue
            vals = np.asarray(vals, np.float64)
            ok = np.isfinite(vals)
            if not ok.any():
                continue
            v = vals[ok]
            name, typ, unit = PROPS[prop]
            if float(v.max() - v.min()) <= 1e-9:
                rest[name] = float(v[0])
                continue
            ch = {'id': f'{lid}|{name}', 'target': lid, 'property': name, 'type': typ, 'unit': unit,
                  'samples': {'t': t[ok].copy(), 'v': v.copy()},
                  'provenance': {'origin': 'measured', 'method': 'frozen-clock browser capture (computed style)'}}
            tw = tw_by.get((lid, prop))
            if tw is not None:
                t0, t1 = tw['delay_ms'] / 1000.0, (tw['delay_ms'] + tw['duration_ms']) / 1000.0
                ch['curve'] = {'keys': [{'t': t0, 'v': tw['from'], 'interp': 'easing', 'easing': easing_of(tw)},
                                        {'t': t1, 'v': tw['to']}]}
                y = eval_keys(ch['curve']['keys'], ch['samples']['t'])
                d = np.abs(y - v)
                ch['fit'] = {'max_err': float(d.max()), 'rms_err': float(np.sqrt(np.mean(d ** 2))), 'unit': unit,
                             'extensions': {'motionk_web': {'span_max_err': tw['max_err'], 'span_rmse': tw['rmse'],
                                                            'delay_ms': tw['delay_ms'],
                                                            'duration_ms': tw['duration_ms']}}}
                if prop in tols:
                    ch['fit']['tol'] = float(tols[prop])
                ch['from_animation'] = chan_anim.get((lid, prop))
            doc['channels'].append(ch)
        if rest:
            ent['rest'] = rest
        doc['entities'][lid] = ent
    doc['animations'] = anims
    doc['quality'] = {'fit': {cid: {'max_err': e} for cid, (e, _, _) in check_fit(doc).items()}}
    return doc


def coverage(doc, min_span=None):
    """Channels whose samples move but that have no curve: kept exactly, not yet simplified."""
    out = []
    for c in doc.get('channels', ()):
        if 'curve' in c or 'samples' not in c:
            continue
        v = arr(c['samples']['v'])
        v = v[np.isfinite(v)]
        span = float(v.max() - v.min()) if len(v) else 0.0
        if span > (min_span or 0.0):
            out.append((c['id'], span))
    return out


def to_program(doc):
    """Spec document (from `from_web`) -> P7 MotionProgram for the existing emitters."""
    tweens = []
    for c in doc.get('channels', ()):
        cv = c.get('curve')
        if not cv or c['property'] not in BACK:
            continue
        k0, k1 = cv['keys'][0], cv['keys'][1]
        ext = c['fit'].get('extensions', {}).get('motionk_web', {})
        tweens.append({'target': doc['entities'][c['target']]['ref']['selector'], 'prop': BACK[c['property']],
                       'delay_ms': ext.get('delay_ms', k0['t'] * 1000.0),
                       'duration_ms': ext.get('duration_ms', (k1['t'] - k0['t']) * 1000.0),
                       'from': k0['v'], 'to': k1['v'], **_tween_fields(k0['easing']),
                       'max_err': ext.get('span_max_err', c['fit']['max_err']),
                       'rmse': ext.get('span_rmse', c['fit'].get('rms_err', 0.0))})
    staggers = []
    for a in doc.get('animations', {}).values():
        if a['type'] != 'stagger':
            continue
        (pname, ft), = a['props'].items()
        ext = a.get('extensions', {}).get('motionk_web', {})
        staggers.append({'targets': [doc['entities'][tg]['ref']['selector'] for tg in a['targets']],
                         'prop': BACK[pname], 'delay_ms': ext.get('delay_ms', a['delay'] * 1000.0),
                         'stagger_ms': ext.get('stagger_ms', a['each'] * 1000.0),
                         'duration_ms': ext.get('duration_ms', a['duration'] * 1000.0),
                         'from': ft['from'], 'to': ft['to'], **_tween_fields(a['easing'])})
    fc = re.search(r'frame_count=(\d+)', doc['asset'].get('notes', ''))
    return {'fps': doc['clock']['rate']['num'] / doc['clock']['rate']['den'],
            'frame_count': int(fc.group(1)) if fc else None,
            'duration_ms': doc['clock'].get('duration', 0.0) * 1000.0,
            'tweens': tweens, 'staggers': staggers}
