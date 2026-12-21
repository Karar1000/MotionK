"""Export MotionK spec v1 documents to USD ASCII (.usda) (P14).

Generates a clean, self-contained .usda stage readable by Houdini, Blender, Unreal, and usdview:
  - Stage metadata: `upAxis = "Y"`, `metersPerUnit`, `timeCodesPerSecond`, `startTimeCode`, `endTimeCode`
  - `object3d` entities -> `def Xform "<name>"` with `xformOp:translate`, `xformOp:orient` (quatf w,x,y,z), `xformOp:scale`
  - `camera` entities   -> `def Camera "<name>"` with `focalLength`, `horizontalAperture`, `verticalAperture`

Zero external dependencies beyond numpy.
"""
import os
import re

import numpy as np

from ..spec.curves import eval_keys
from ..spec.io import arr


def _prim_name(name):
    """Sanitize an entity name into a valid USD identifier."""
    s = re.sub(r'[^a-zA-Z0-9_]', '_', str(name))
    if not s or s[0].isdigit():
        s = '_' + s
    return s


def _fmt(v):
    return f'{float(v):.6g}'


def _sample_channel(ch, doc, fps):
    s = ch.get('samples')
    if isinstance(s, dict) and 't' in s and 'v' in s:
        t = arr(s['t'])
        v = arr(s['v'])
        w = {'scalar': 1, 'vec2': 2, 'vec3': 3, 'vec4': 4, 'quat': 4}.get(ch['type'], 1)
        v = v.reshape(-1, w)
        ok = np.isfinite(t) & np.all(np.isfinite(v), axis=1)
        return t[ok], v[ok]
    cv = ch.get('curve')
    if isinstance(cv, dict) and cv.get('keys'):
        keys = cv['keys']
        t0, t1 = float(keys[0]['t']), float(keys[-1]['t'])
        n = max(2, int(round((t1 - t0) * fps)) + 1)
        t = np.linspace(t0, t1, n, dtype=np.float64)
        y = eval_keys(keys, t, ch['type'], doc.get('tokens'))
        if y.ndim == 1:
            y = y[:, None]
        return t, y
    return None, None


def to_usda(doc):
    """Convert a MotionK spec v1 dict to a USD ASCII (.usda) string."""
    rate = doc['clock']['rate']
    fps = float(rate['num']) / float(rate['den'])
    f_off = float(doc['clock'].get('frame_offset', 0.0))
    dur = float(doc['clock'].get('duration', 0.0))
    f_start = f_off
    f_end = f_off + dur * fps

    world = (doc.get('spaces') or {}).get('world') or {}
    up_axis = world.get('up_axis', 'Y')
    mpu = float(world.get('meters_per_unit', 1.0))

    lines = [
        '#usda 1.0',
        '(',
        f'    doc = "Exported from {doc.get("asset", {}).get("generator", "MotionK")} (spec v{doc.get("motionk", "1.0")})"',
        f'    upAxis = "{up_axis}"',
        f'    metersPerUnit = {_fmt(mpu)}',
        f'    timeCodesPerSecond = {_fmt(fps)}',
        f'    framesPerSecond = {_fmt(fps)}',
        f'    startTimeCode = {_fmt(f_start)}',
        f'    endTimeCode = {_fmt(f_end)}',
        ')',
        '',
    ]

    # Index channels by target entity
    by_target = {}
    for ch in doc.get('channels', ()):
        by_target.setdefault(ch.get('target'), {})[ch.get('property')] = ch

    entities = doc.get('entities', {})
    for name, ent in entities.items():
        kind = ent.get('kind')
        if kind not in ('object3d', 'camera'):
            continue
        usd_type = 'Camera' if kind == 'camera' else 'Xform'
        pname = _prim_name(name)
        lines.append(f'def {usd_type} "{pname}"')
        lines.append('{')

        ch_map = by_target.get(name, {})
        ops = []
        if 'translation' in ch_map:
            t, v = _sample_channel(ch_map['translation'], doc, fps)
            if t is not None and len(t):
                ops.append('"xformOp:translate"')
                if len(t) == 1:
                    lines.append(f'    double3 xformOp:translate = ({_fmt(v[0, 0])}, {_fmt(v[0, 1])}, {_fmt(v[0, 2])})')
                else:
                    lines.append('    double3 xformOp:translate.timeSamples = {')
                    for ti, vi in zip(t, v):
                        fc = f_off + ti * fps
                        lines.append(f'        {_fmt(fc)}: ({_fmt(vi[0])}, {_fmt(vi[1])}, {_fmt(vi[2])}),')
                    lines.append('    }')

        if 'rotation' in ch_map:
            t, v = _sample_channel(ch_map['rotation'], doc, fps)
            if t is not None and len(t):
                # MotionK quat is [x, y, z, w]; USD quatf is (w, x, y, z)
                ops.append('"xformOp:orient"')
                if len(t) == 1:
                    x, y, z, w = v[0]
                    lines.append(f'    quatf xformOp:orient = ({_fmt(w)}, {_fmt(x)}, {_fmt(y)}, {_fmt(z)})')
                else:
                    lines.append('    quatf xformOp:orient.timeSamples = {')
                    for ti, vi in zip(t, v):
                        fc = f_off + ti * fps
                        x, y, z, w = vi
                        lines.append(f'        {_fmt(fc)}: ({_fmt(w)}, {_fmt(x)}, {_fmt(y)}, {_fmt(z)}),')
                    lines.append('    }')

        if 'scale' in ch_map:
            t, v = _sample_channel(ch_map['scale'], doc, fps)
            if t is not None and len(t):
                if v.shape[1] == 1:
                    v = np.repeat(v, 3, axis=1)
                ops.append('"xformOp:scale"')
                if len(t) == 1:
                    lines.append(f'    float3 xformOp:scale = ({_fmt(v[0, 0])}, {_fmt(v[0, 1])}, {_fmt(v[0, 2])})')
                else:
                    lines.append('    float3 xformOp:scale.timeSamples = {')
                    for ti, vi in zip(t, v):
                        fc = f_off + ti * fps
                        lines.append(f'        {_fmt(fc)}: ({_fmt(vi[0])}, {_fmt(vi[1])}, {_fmt(vi[2])}),')
                    lines.append('    }')

        if ops:
            lines.append(f'    uniform token[] xformOpOrder = [{", ".join(ops)}]')

        if kind == 'camera':
            lens = ent.get('lens') or {}
            img_px = lens.get('image_px') or [1920, 1080]
            w_px, h_px = float(img_px[0]), float(img_px[1])
            fx = float(lens.get('fx', w_px))
            h_ap_mm = 36.0
            v_ap_mm = h_ap_mm * (h_px / max(w_px, 1e-6))
            focal_mm = fx * h_ap_mm / max(w_px, 1e-6)
            lines.append(f'    float focalLength = {_fmt(focal_mm)}')
            lines.append(f'    float horizontalAperture = {_fmt(h_ap_mm)}')
            lines.append(f'    float verticalAperture = {_fmt(v_ap_mm)}')
            lines.append(f'    float2 clippingRange = ({_fmt(lens.get("near", 0.01))}, {_fmt(lens.get("far", 1000.0))})')

        lines.append('}')
        lines.append('')

    return '\n'.join(lines)


def export_usd(doc, path):
    """Write a USD ASCII (.usda) file to `path`."""
    path = os.path.abspath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write(to_usda(doc))
    return path
