"""Read, write and validate MotionK spec documents (docs/MOTION_SPEC.md).

In memory a document is plain dicts and lists, with numpy arrays allowed wherever the spec has a number array
(samples, signals). `save` writes arrays above `buffer_min` elements to a little-endian sidecar `<name>.bin`
(glTF-style buffer references) and smaller ones inline; `load` turns buffer references back into arrays.
"""
import copy
import json
import os
import numpy as np

from .curves import WIDTH, eval_keys, NotEvaluable, resolve

SPEC_VERSION = '1.0'
SCHEMA_PATH = os.path.join(os.path.dirname(__file__), 'schema', 'motionk-1.0.schema.json')
SUPPORTED_EXTENSIONS = set()
_DT = {'f4': '<f4', 'f8': '<f8', 'i4': '<i4', 'u1': 'u1'}


def exact_rate(fps):
    """Frame rate as an exact fraction: 24 -> (24, 1), 23.976 -> (24000, 1001), 29.97 -> (30000, 1001)."""
    from fractions import Fraction
    fps = float(fps)
    if abs(fps - round(fps)) < 1e-6:
        return int(round(fps)), 1
    n = round(fps * 1.001)                               # NTSC family: N * 1000 / 1001
    if abs(fps - n * 1000 / 1001) < 2e-3:
        return int(n * 1000), 1001
    f = Fraction(fps).limit_denominator(1000)
    return f.numerator, f.denominator


def new_doc(generator='MotionK', rate=(24, 1), source=None, **fields):
    if not isinstance(rate, (tuple, list)):
        rate = exact_rate(rate)
    doc = {'motionk': SPEC_VERSION, 'asset': {'generator': generator},
           'clock': {'rate': {'num': int(rate[0]), 'den': int(rate[1])}}, 'entities': {}, 'channels': []}
    if source:
        doc['asset']['source'] = source
    doc.update(fields)
    return doc


# ---------------------------------------------------------------- arrays inside a document
def _array_slots(doc):
    """Yield (container, key) for every number array the spec allows to live in a buffer."""
    for ch in doc.get('channels', ()):
        s = ch.get('samples')
        if isinstance(s, dict):
            for k in ('t', 'v', 'sigma', 'flags'):
                if k in s:
                    yield s, k
    for dr in doc.get('drivers', {}).values():
        s = dr.get('signal')
        if isinstance(s, dict):
            for k in ('t', 'v', 'sigma', 'flags'):
                if k in s:
                    yield s, k


def _plain(o):
    if isinstance(o, np.ndarray):
        if o.dtype.kind == 'f' and not np.isfinite(o).all():
            return [None if not np.isfinite(x) else float(x) for x in o.ravel()]   # missing value -> null
        return o.tolist()
    if isinstance(o, np.generic):
        return o.item()
    raise TypeError(f'not JSON serialisable: {type(o)}')


def save(doc, path, buffer_min=4096):
    """Write `doc` to `path` (JSON). Arrays with more than `buffer_min` elements go to `<path stem>.bin`."""
    out = copy.copy(doc)
    out['channels'] = [dict(c, samples=dict(c['samples'])) if 'samples' in c else dict(c) for c in doc.get('channels', ())]
    if 'drivers' in doc:
        out['drivers'] = {k: dict(d, signal=dict(d['signal'])) if 'signal' in d else dict(d)
                          for k, d in doc['drivers'].items()}
    blob = bytearray()
    for cont, key in _array_slots(out):
        a = cont[key]
        if isinstance(a, np.ndarray) and a.size > buffer_min:
            code = {np.dtype('float32'): 'f4', np.dtype('int32'): 'i4', np.dtype('uint8'): 'u1'}.get(a.dtype, 'f8')
            b = np.ascontiguousarray(a, _DT[code]).tobytes()
            while len(blob) % 8:
                blob.append(0)
            cont[key] = {'buffer': 0, 'offset': len(blob), 'count': int(a.size), 'dtype': code}
            blob += b
    bin_name = os.path.splitext(os.path.basename(path))[0] + '.bin'
    if blob:
        with open(os.path.join(os.path.dirname(os.path.abspath(path)), bin_name), 'wb') as fh:
            fh.write(blob)
        out['buffers'] = [{'uri': bin_name, 'byteLength': len(blob)}]
    else:
        out.pop('buffers', None)
    with open(path, 'w', encoding='utf-8') as fh:
        json.dump(out, fh, default=_plain, indent=1, ensure_ascii=False, allow_nan=False)
    return path


def load(path):
    """Read a document; buffer references become numpy arrays, inline number lists stay lists."""
    with open(path, encoding='utf-8') as fh:
        doc = json.load(fh)
    bufs = []
    for b in doc.get('buffers', ()):
        with open(os.path.join(os.path.dirname(os.path.abspath(path)), b['uri']), 'rb') as fh:
            bufs.append(fh.read())
    for cont, key in _array_slots(doc):
        r = cont[key]
        if isinstance(r, dict) and 'buffer' in r:
            cont[key] = np.frombuffer(bufs[r['buffer']], _DT[r['dtype']], r['count'], r['offset']).copy()
    return doc


def arr(a):
    """A samples array as float64 numpy (accepts lists with None for missing values)."""
    if isinstance(a, np.ndarray):
        return a.astype(np.float64, copy=False)
    return np.array([np.nan if x is None else x for x in a], np.float64)


# ---------------------------------------------------------------- validation
def _schema_view(doc):
    """Copy of `doc` that the JSON Schema can check: arrays shortened (their lengths are checked semantically)."""
    v = copy.deepcopy({k: val for k, val in doc.items() if k not in ('channels', 'drivers')})
    v['channels'] = []
    for c in doc.get('channels', ()):
        c2 = {k: val for k, val in c.items() if k != 'samples'}
        if 'samples' in c:
            c2['samples'] = {k: (val[:4].tolist() if isinstance(val, np.ndarray) else val[:4] if isinstance(val, list) else val)
                             for k, val in c['samples'].items()}
        v['channels'].append(c2)
    if 'drivers' in doc:
        v['drivers'] = {}
        for k, d in doc['drivers'].items():
            d2 = {kk: vv for kk, vv in d.items() if kk != 'signal'}
            if 'signal' in d:
                d2['signal'] = {kk: (vv[:4].tolist() if isinstance(vv, np.ndarray) else vv[:4] if isinstance(vv, list) else vv)
                                for kk, vv in d['signal'].items()}
            v['drivers'][k] = d2
    return json.loads(json.dumps(v, default=_plain))


def validate(doc, schema=True):
    """Return a list of problems (empty = valid): JSON Schema first, then the rules the schema can't express."""
    errs = []
    if schema:
        try:
            import jsonschema
            with open(SCHEMA_PATH, encoding='utf-8') as fh:
                sch = json.load(fh)
            for e in sorted(jsonschema.Draft202012Validator(sch).iter_errors(_schema_view(doc)), key=lambda e: list(e.path)):
                errs.append(f'schema: /{"/".join(map(str, e.path))}: {e.message[:200]}')
        except ImportError:
            errs.append('schema: jsonschema not installed (pip install jsonschema); semantic checks only')
    if str(doc.get('motionk', '')).split('.')[0] != '1':
        errs.append(f'version: motionk {doc.get("motionk")!r} is not 1.x')
    ents = doc.get('entities', {})
    drivers = set(doc.get('drivers', {})) | {'time'}
    anims = doc.get('animations', {})
    trigs = doc.get('triggers', {})
    tokens = doc.get('tokens')
    for name, e in ents.items():
        seen, p = {name}, e.get('parent')
        while p is not None:
            if p not in ents:
                errs.append(f'entity {name}: parent {p!r} does not exist'); break
            if p in seen:
                errs.append(f'entity {name}: parent cycle'); break
            seen.add(p); p = ents[p].get('parent')
        if e.get('space') and e['space'] not in doc.get('spaces', {}) and e['space'] not in ents:
            errs.append(f'entity {name}: space {e["space"]!r} is not in spaces')
    ids = set()
    for c in doc.get('channels', ()):
        cid = c.get('id', '?')
        if cid in ids:
            errs.append(f'channel {cid}: duplicate id')
        ids.add(cid)
        if c.get('target') not in ents:
            errs.append(f'channel {cid}: target {c.get("target")!r} is not an entity')
        if c.get('driver', 'time') not in drivers:
            errs.append(f'channel {cid}: driver {c.get("driver")!r} is not in drivers')
        if c.get('from_animation') and c['from_animation'] not in anims:
            errs.append(f'channel {cid}: from_animation {c["from_animation"]!r} does not exist')
        w = WIDTH.get(c.get('type'))
        s = c.get('samples')
        if isinstance(s, dict) and 't' in s and 'v' in s and w and not isinstance(s['t'], dict):
            t, v = arr(s['t']), s['v']
            nv = v.size if isinstance(v, np.ndarray) else len(v)
            if c.get('type') == 'color' and nv == 4 * len(t):
                w = 4
            if nv != w * len(t):
                errs.append(f'channel {cid}: {nv} values for {len(t)} times x width {w}')
            if len(t) > 1 and np.any(np.diff(t) < 0):
                errs.append(f'channel {cid}: sample times go backwards')
            for k in ('sigma', 'flags'):
                if k in s and len(arr(s[k])) != len(t):
                    errs.append(f'channel {cid}: samples.{k} length differs from samples.t')
            if c.get('type') == 'quat' and nv == w * len(t):
                q = arr(v).reshape(-1, 4)
                n = np.linalg.norm(q[np.isfinite(q).all(1)], axis=1)
                if len(n) and np.abs(n - 1).max() > 1e-6:
                    errs.append(f'channel {cid}: quaternion samples are not unit length')
        cv = c.get('curve')
        if isinstance(cv, dict) and cv.get('keys'):
            kt = [k['t'] for k in cv['keys']]
            if any(b < a for a, b in zip(kt, kt[1:])):
                errs.append(f'channel {cid}: curve keys are not in time order')
            for k0, k1 in zip(cv['keys'], cv['keys'][1:]):
                if k0.get('interp') == 'bezier':
                    h = k1['t'] - k0['t']
                    dt_o = (k0.get('out') or [h / 3])[0]; dt_i = (k1.get('in') or [-h / 3])[0]
                    if not (0 <= dt_o <= h and -h <= dt_i <= 0):
                        errs.append(f'channel {cid}: bezier handles at t={k0["t"]} go backwards in time')
                if c.get('type') == 'quat' and k0.get('interp') == 'bezier':
                    errs.append(f'channel {cid}: quaternion curves use slerp, not bezier')
            if s is not None and 'fit' not in c:
                errs.append(f'channel {cid}: has samples and a curve but no fit (rule 3)')
            if any(k.get('interp') == 'noise' for k in cv['keys']) and s is None:
                errs.append(f'channel {cid}: reserved `noise` keys need samples in v1.0')
    for aid, a in anims.items():
        for tg in ([a['target']] if 'target' in a else []) + list(a.get('targets', ())):
            if tg not in ents:
                errs.append(f'animation {aid}: target {tg!r} is not an entity')
        if a.get('base') and a['base'] not in anims:
            errs.append(f'animation {aid}: base {a["base"]!r} does not exist')
        for ch in a.get('children', ()):
            if ch['ref'] not in anims:
                errs.append(f'animation {aid}: child {ch["ref"]!r} does not exist')
        if a.get('trigger') and a['trigger'] not in trigs:
            errs.append(f'animation {aid}: trigger {a["trigger"]!r} does not exist')
        if a.get('input') and a['input'] not in drivers:
            errs.append(f'animation {aid}: input {a["input"]!r} is not a driver')
        for key in ('easing', 'model'):
            if isinstance(a.get(key), str):
                try:
                    resolve(a[key], tokens)
                except (KeyError, TypeError):
                    errs.append(f'animation {aid}: {key} reference {a[key]!r} does not resolve in tokens')
    for t in doc.get('extensionsRequired', ()):
        if t not in SUPPORTED_EXTENSIONS:
            errs.append(f'extension {t!r} is required but not supported by this reader')
    return errs


def check_fit(doc, slack=1e-9):
    """Rule 3: evaluate every channel's curve at its own sample times and compare with the samples.
    Returns {channel id: (measured max error, stated fit.max_err, ok)}. Missing samples (NaN) are skipped."""
    res = {}
    tokens = doc.get('tokens')
    for c in doc.get('channels', ()):
        cv, s = c.get('curve'), c.get('samples')
        if not (isinstance(cv, dict) and cv.get('keys') and isinstance(s, dict)):
            continue
        t, v = arr(s['t']), arr(s['v'])
        try:
            y = eval_keys(cv['keys'], t, c['type'], tokens)
        except NotEvaluable:
            continue
        v = v.reshape(y.shape)
        d = np.abs(y - v)
        if d.ndim > 1:      # q and -q are the same rotation: compare against the closer sign, per sample
            d = d.max(1) if c['type'] != 'quat' else np.minimum(d.max(1), np.abs(y + v).max(1))
        ok = np.isfinite(d)
        err = float(d[ok].max()) if ok.any() else 0.0
        stated = float(c.get('fit', {}).get('max_err', 0.0))
        res[c['id']] = (err, stated, err <= stated * (1 + 1e-6) + slack)
    return res
