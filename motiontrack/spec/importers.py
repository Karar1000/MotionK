"""Import glTF 2.0 (.gltf), USD ASCII (.usda), and Lottie JSON into MotionK spec v1 (P15).

Zero external dependencies beyond numpy. Every imported document passes `motiontrack.spec.validate(doc)`.
"""
import base64
import json
import math
import os
import re
from pathlib import Path

import numpy as np

from ..spec.io import new_doc

_GLTF_DT = {
    5120: '<i1',
    5121: '<u1',
    5122: '<i2',
    5123: '<u2',
    5125: '<u4',
    5126: '<f4',
}
_GLTF_W = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4, 'MAT4': 16}


def _read_gltf_buffer(buf, base_dir):
    uri = buf.get('uri', '')
    if uri.startswith('data:'):
        _, b64 = uri.split(',', 1)
        return base64.b64decode(b64)
    return Path(os.path.join(base_dir, uri)).read_bytes()


def _read_gltf_accessor(gltf, bufs, acc_idx):
    acc = gltf['accessors'][acc_idx]
    bv = gltf['bufferViews'][acc['bufferView']]
    raw = bufs[bv['buffer']]
    dt = np.dtype(_GLTF_DT[acc['componentType']])
    w = _GLTF_W[acc['type']]
    offset = int(bv.get('byteOffset', 0)) + int(acc.get('byteOffset', 0))
    count = int(acc['count'])
    stride = bv.get('byteStride')
    if stride and stride != dt.itemsize * w:
        out = np.empty((count, w), dtype=np.float64)
        for i in range(count):
            pos = offset + i * int(stride)
            out[i] = np.frombuffer(raw, dtype=dt, count=w, offset=pos).astype(np.float64)
        return out if w > 1 else out[:, 0]
    arr = np.frombuffer(raw, dtype=dt, count=count * w, offset=offset).astype(np.float64)
    return arr.reshape(count, w) if w > 1 else arr


def from_gltf(path_or_dict, base_dir=None, fps=24.0):
    """Import a glTF 2.0 document into a MotionK spec v1 dict."""
    if isinstance(path_or_dict, (str, os.PathLike)):
        path = os.path.abspath(str(path_or_dict))
        base_dir = base_dir or os.path.dirname(path)
        gltf = json.loads(Path(path).read_text(encoding='utf-8'))
        src_uri = os.path.basename(path)
    else:
        gltf = path_or_dict
        base_dir = base_dir or os.getcwd()
        src_uri = ''

    bufs = [_read_gltf_buffer(b, base_dir) for b in gltf.get('buffers', ())]
    nodes = gltf.get('nodes', ())
    cameras = gltf.get('cameras', ())

    # Map child -> parent
    parent_of = {}
    for idx, node in enumerate(nodes):
        for kid in node.get('children', ()):
            parent_of[int(kid)] = idx

    # Unique entity name per node
    names = []
    seen = set()
    for idx, node in enumerate(nodes):
        base_name = str(node.get('name') or f'node_{idx}')
        name = base_name
        k = 1
        while name in seen:
            name = f'{base_name}_{k}'
            k += 1
        seen.add(name)
        names.append(name)

    doc = new_doc(
        generator=gltf.get('asset', {}).get('generator', 'glTF'),
        rate=fps,
        source={'kind': 'file', 'uri': src_uri} if src_uri else {'kind': 'file'},
    )
    doc['spaces'] = {'world': {'kind': 'world3d', 'up_axis': 'Y', 'meters_per_unit': 1.0}}
    prov = {'origin': 'declared', 'method': 'imported from glTF 2.0'}

    animated_pairs = set()
    max_t = 0.0

    for idx, node in enumerate(nodes):
        name = names[idx]
        if 'camera' in node:
            cam = cameras[node['camera']]
            persp = cam.get('perspective') or {}
            yfov = float(persp.get('yfov', math.radians(45.0)))
            aspect = float(persp.get('aspectRatio', 16.0 / 9.0))
            h_px = 1080
            w_px = int(round(h_px * aspect))
            fy = 0.5 * h_px / max(math.tan(0.5 * yfov), 1e-6)
            ent = {
                'kind': 'camera',
                'space': 'world',
                'name': name,
                'lens': {
                    'projection': 'perspective',
                    'image_px': [w_px, h_px],
                    'fx': fy, 'fy': fy,
                    'cx': w_px * 0.5 - 0.5, 'cy': h_px * 0.5 - 0.5,
                    'near': float(persp.get('znear', 0.01)),
                    'far': float(persp.get('zfar', 1000.0)),
                },
            }
        else:
            ent = {'kind': 'object3d', 'space': 'world', 'name': name}
        if idx in parent_of:
            ent['parent'] = names[parent_of[idx]]
        doc['entities'][name] = ent

    for anim in gltf.get('animations', ()):
        samplers = anim.get('samplers', ())
        for ch in anim.get('channels', ()):
            tgt = ch.get('target') or {}
            nidx = tgt.get('node')
            path = tgt.get('path')
            if nidx is None or path not in ('translation', 'rotation', 'scale'):
                continue
            samp = samplers[ch['sampler']]
            t = _read_gltf_accessor(gltf, bufs, samp['input'])
            v = _read_gltf_accessor(gltf, bufs, samp['output'])
            if len(t) == 0:
                continue
            max_t = max(max_t, float(t[-1]))
            name = names[int(nidx)]
            animated_pairs.add((int(nidx), path))
            if path == 'rotation':
                norms = np.linalg.norm(v, axis=1, keepdims=True)
                v = np.where(norms > 1e-12, v / np.maximum(norms, 1e-12), np.array([0.0, 0.0, 0.0, 1.0]))
                typ, unit = 'quat', '1'
            elif path == 'translation':
                typ, unit = 'vec3', 'm'
            else:
                typ, unit = 'vec3', '1'
            doc['channels'].append({
                'id': f'{name}.{path}',
                'target': name,
                'property': path,
                'type': typ,
                'unit': unit,
                'samples': {'t': t.copy(), 'v': v.reshape(-1).copy()},
                'provenance': dict(prov),
            })

    # Static TRS properties directly on nodes
    for idx, node in enumerate(nodes):
        name = names[idx]
        for path, typ, unit in (('translation', 'vec3', 'm'), ('rotation', 'quat', '1'), ('scale', 'vec3', '1')):
            if (idx, path) in animated_pairs or path not in node:
                continue
            vals = np.asarray(node[path], dtype=np.float64)
            if path == 'rotation':
                n = float(np.linalg.norm(vals))
                if n > 1e-12:
                    vals = vals / n
            doc['channels'].append({
                'id': f'{name}.{path}',
                'target': name,
                'property': path,
                'type': typ,
                'unit': unit,
                'samples': {'t': np.array([0.0]), 'v': vals.reshape(-1)},
                'provenance': dict(prov),
            })

    doc['clock']['duration'] = max_t
    return doc


# ---------------------------------------------------------------------- USD ASCII (.usda) importer
_META_NUM_RE = re.compile(r'^\s*(\w+)\s*=\s*([-\d.eE+]+)', re.MULTILINE)
_META_STR_RE = re.compile(r'^\s*(\w+)\s*=\s*"([^"]*)"', re.MULTILINE)
_PRIM_RE = re.compile(r'def\s+(Xform|Camera)\s+"([^"]+)"\s*\{([^}]*(?:\{[^}]*\}[^}]*)*)\}', re.DOTALL)
_TS_BLOCK_RE = re.compile(
    r'(?:double3|float3|quatf|quatd)\s+xformOp:(translate|orient|scale)\.timeSamples\s*=\s*\{([^}]*)\}',
    re.DOTALL,
)
_TS_LINE_RE = re.compile(r'([-\d.eE+]+)\s*:\s*\(([^)]+)\)')
_CONST_OP_RE = re.compile(
    r'(?:double3|float3|quatf|quatd)\s+xformOp:(translate|orient|scale)\s*=\s*\(([^)]+)\)'
)
_SCALAR_ATTR_RE = re.compile(r'float\s+(focalLength|horizontalAperture|verticalAperture)\s*=\s*([-\d.eE+]+)')


_PRIM_HDR_RE = re.compile(r'def\s+(Xform|Camera)\s+"([^"]+)"\s*\{')


def _iter_usd_prims(text):
    """Yield (usd_type, prim_name, body_text) for every top-level Xform/Camera prim."""
    pos = 0
    while True:
        m = _PRIM_HDR_RE.search(text, pos)
        if not m:
            break
        start = m.end()
        depth = 1
        i = start
        while i < len(text) and depth > 0:
            if text[i] == '{':
                depth += 1
            elif text[i] == '}':
                depth -= 1
            i += 1
        yield m.group(1), m.group(2), text[start:i - 1]
        pos = i


def from_usda(path_or_text):
    """Import a USD ASCII (.usda) stage (as produced by MotionK or standard tools) into spec v1."""
    if os.path.isfile(str(path_or_text)):
        path = os.path.abspath(str(path_or_text))
        text = Path(path).read_text(encoding='utf-8')
        src_uri = os.path.basename(path)
    else:
        text = str(path_or_text)
        src_uri = ''

    # Header metadata inside the first (...) block
    meta_block = ''
    m_hdr = re.search(r'#usda\s+[\d.]+\s*\((.*?)\)', text, re.DOTALL)
    if m_hdr:
        meta_block = m_hdr.group(1)

    meta_num = {k: float(v) for k, v in _META_NUM_RE.findall(meta_block)}
    meta_str = {k: v for k, v in _META_STR_RE.findall(meta_block)}

    fps = meta_num.get('timeCodesPerSecond', meta_num.get('framesPerSecond', 24.0))
    f_start = meta_num.get('startTimeCode', 0.0)
    f_end = meta_num.get('endTimeCode', f_start)
    up_axis = meta_str.get('upAxis', 'Y')
    mpu = meta_num.get('metersPerUnit', 1.0)

    doc = new_doc(
        generator='USD',
        rate=fps,
        source={'kind': 'file', 'uri': src_uri} if src_uri else {'kind': 'file'},
    )
    doc['clock']['frame_offset'] = float(f_start)
    doc['clock']['duration'] = max(0.0, float(f_end - f_start) / max(fps, 1e-6))
    doc['spaces'] = {'world': {'kind': 'world3d', 'up_axis': up_axis, 'meters_per_unit': float(mpu)}}
    prov = {'origin': 'declared', 'method': 'imported from USD ASCII'}

    max_t = doc['clock']['duration']

    for usd_type, prim_name, body in _iter_usd_prims(text):
        if usd_type == 'Camera':
            attrs = {k: float(v) for k, v in _SCALAR_ATTR_RE.findall(body)}
            focal = attrs.get('focalLength', 50.0)
            hap = attrs.get('horizontalAperture', 36.0)
            vap = attrs.get('verticalAperture', 20.25)
            w_px = 1920
            h_px = int(round(w_px * (vap / max(hap, 1e-6))))
            fx = focal * w_px / max(hap, 1e-6)
            fy = focal * h_px / max(vap, 1e-6)
            doc['entities'][prim_name] = {
                'kind': 'camera', 'space': 'world', 'name': prim_name,
                'lens': {
                    'projection': 'perspective', 'image_px': [w_px, h_px],
                    'fx': fx, 'fy': fy, 'cx': w_px * 0.5 - 0.5, 'cy': h_px * 0.5 - 0.5,
                },
            }
        else:
            doc['entities'][prim_name] = {'kind': 'object3d', 'space': 'world', 'name': prim_name}

        seen_ops = set()
        for op, block in _TS_BLOCK_RE.findall(body):
            seen_ops.add(op)
            ts, vs = [], []
            for tc_s, tuple_s in _TS_LINE_RE.findall(block):
                vals = [float(x.strip()) for x in tuple_s.split(',')]
                ts.append((float(tc_s) - f_start) / max(fps, 1e-6))
                if op == 'orient':
                    # USD quatf is (w, x, y, z) -> MotionK quat is [x, y, z, w]
                    w, x, y, z = vals
                    q = np.array([x, y, z, w], dtype=np.float64)
                    n = float(np.linalg.norm(q))
                    vals = (q / n).tolist() if n > 1e-12 else [0.0, 0.0, 0.0, 1.0]
                vs.append(vals)
            if not ts:
                continue
            max_t = max(max_t, max(ts))
            prop, typ, unit = {
                'translate': ('translation', 'vec3', 'm'),
                'orient': ('rotation', 'quat', '1'),
                'scale': ('scale', 'vec3', '1'),
            }[op]
            doc['channels'].append({
                'id': f'{prim_name}.{prop}',
                'target': prim_name,
                'property': prop,
                'type': typ,
                'unit': unit,
                'samples': {'t': np.array(ts, dtype=np.float64), 'v': np.array(vs, dtype=np.float64).reshape(-1)},
                'provenance': dict(prov),
            })

        for op, tuple_s in _CONST_OP_RE.findall(body):
            if op in seen_ops:
                continue
            vals = [float(x.strip()) for x in tuple_s.split(',')]
            if op == 'orient':
                w, x, y, z = vals
                q = np.array([x, y, z, w], dtype=np.float64)
                n = float(np.linalg.norm(q))
                vals = (q / n).tolist() if n > 1e-12 else [0.0, 0.0, 0.0, 1.0]
            prop, typ, unit = {
                'translate': ('translation', 'vec3', 'm'),
                'orient': ('rotation', 'quat', '1'),
                'scale': ('scale', 'vec3', '1'),
            }[op]
            doc['channels'].append({
                'id': f'{prim_name}.{prop}',
                'target': prim_name,
                'property': prop,
                'type': typ,
                'unit': unit,
                'samples': {'t': np.array([0.0]), 'v': np.array(vals, dtype=np.float64)},
                'provenance': dict(prov),
            })

    doc['clock']['duration'] = max_t
    return doc


# ---------------------------------------------------------------------- Lottie JSON importer
def _lottie_ease(kf):
    o = kf.get('o') or {}
    i = kf.get('i') or {}
    ox = o.get('x', [0.0])
    oy = o.get('y', [0.0])
    ix = i.get('x', [1.0])
    iy = i.get('y', [1.0])
    x1 = float(ox[0] if isinstance(ox, list) else ox)
    y1 = float(oy[0] if isinstance(oy, list) else oy)
    x2 = float(ix[0] if isinstance(ix, list) else ix)
    y2 = float(iy[0] if isinstance(iy, list) else iy)
    if abs(x1) < 1e-6 and abs(y1) < 1e-6 and abs(x2 - 1.0) < 1e-6 and abs(y2 - 1.0) < 1e-6:
        return {'type': 'linear'}
    return {'type': 'cubic-bezier', 'p': [x1, y1, x2, y2]}


def _import_lottie_scalar(doc, lid, prop_name, unit, lp, fps, scale=1.0):
    if not isinstance(lp, dict):
        return None
    if lp.get('a', 0) == 0:
        return float(lp['k']) * scale
    kfs = lp.get('k') or []
    if not kfs:
        return None
    keys = []
    for idx, kf in enumerate(kfs):
        t_s = float(kf['t']) / max(fps, 1e-6)
        sval = kf['s'][0] if isinstance(kf['s'], list) else kf['s']
        val = float(sval) * scale
        if idx < len(kfs) - 1:
            keys.append({'t': t_s, 'v': val, 'interp': 'easing', 'easing': _lottie_ease(kf)})
        else:
            keys.append({'t': t_s, 'v': val})
    doc['channels'].append({
        'id': f'{lid}|{prop_name}',
        'target': lid,
        'property': prop_name,
        'type': 'scalar',
        'unit': unit,
        'curve': {'keys': keys},
        'provenance': {'origin': 'declared', 'method': 'imported from Lottie JSON'},
    })
    return None


def _import_lottie_vec2(doc, lid, px_name, py_name, unit, lp, fps, scale=1.0):
    if not isinstance(lp, dict):
        return {}
    if lp.get('a', 0) == 0:
        k = lp.get('k') or [0.0, 0.0]
        return {px_name: float(k[0]) * scale, py_name: float(k[1]) * scale}
    kfs = lp.get('k') or []
    if not kfs:
        return {}
    keys_x, keys_y = [], []
    for idx, kf in enumerate(kfs):
        t_s = float(kf['t']) / max(fps, 1e-6)
        sv = kf['s']
        vx, vy = float(sv[0]) * scale, float(sv[1]) * scale
        if idx < len(kfs) - 1:
            ease = _lottie_ease(kf)
            keys_x.append({'t': t_s, 'v': vx, 'interp': 'easing', 'easing': ease})
            keys_y.append({'t': t_s, 'v': vy, 'interp': 'easing', 'easing': ease})
        else:
            keys_x.append({'t': t_s, 'v': vx})
            keys_y.append({'t': t_s, 'v': vy})
    prov = {'origin': 'declared', 'method': 'imported from Lottie JSON'}
    doc['channels'].append({
        'id': f'{lid}|{px_name}', 'target': lid, 'property': px_name, 'type': 'scalar', 'unit': unit,
        'curve': {'keys': keys_x}, 'provenance': dict(prov),
    })
    doc['channels'].append({
        'id': f'{lid}|{py_name}', 'target': lid, 'property': py_name, 'type': 'scalar', 'unit': unit,
        'curve': {'keys': keys_y}, 'provenance': dict(prov),
    })
    return {}


def from_lottie(path_or_dict):
    """Import a Lottie JSON document into a MotionK spec v1 dict."""
    if isinstance(path_or_dict, (str, os.PathLike)):
        path = os.path.abspath(str(path_or_dict))
        lt = json.loads(Path(path).read_text(encoding='utf-8'))
        src_uri = os.path.basename(path)
    else:
        lt = path_or_dict
        src_uri = ''

    fps = float(lt.get('fr', 60.0))
    ip = float(lt.get('ip', 0.0))
    op = float(lt.get('op', ip))
    doc = new_doc(
        generator=lt.get('nm', 'Lottie'),
        rate=fps,
        source={'kind': 'file', 'uri': src_uri} if src_uri else {'kind': 'file'},
    )
    doc['clock']['duration'] = max(0.0, (op - ip) / max(fps, 1e-6))
    doc['spaces'] = {
        'viewport': {
            'kind': 'screen',
            'width': float(lt.get('w', 1440)),
            'height': float(lt.get('h', 900)),
            'device_pixel_ratio': 1.0,
        }
    }

    seen = set()
    for idx, layer in enumerate(lt.get('layers', ())):
        base = str(layer.get('nm') or f'layer_{idx + 1}')
        lid = base
        k = 1
        while lid in seen:
            lid = f'{base}_{k}'
            k += 1
        seen.add(lid)
        ks = layer.get('ks') or {}
        rest = {}
        o_rest = _import_lottie_scalar(doc, lid, 'opacity', '1', ks.get('o'), fps, scale=0.01)
        if o_rest is not None:
            rest['opacity'] = o_rest
        r_rest = _import_lottie_scalar(doc, lid, 'rotation', 'deg', ks.get('r'), fps, scale=1.0)
        if r_rest is not None:
            rest['rotation'] = r_rest
        rest.update(_import_lottie_vec2(doc, lid, 'translation.x', 'translation.y', 'px', ks.get('p'), fps, scale=1.0))
        rest.update(_import_lottie_vec2(doc, lid, 'scale.x', 'scale.y', '1', ks.get('s'), fps, scale=0.01))
        ent = {'kind': 'layer2d', 'space': 'viewport', 'name': lid}
        if rest:
            ent['rest'] = rest
        doc['entities'][lid] = ent

    return doc
