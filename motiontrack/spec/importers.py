"""Import glTF 2.0 (.gltf), USD, and Lottie JSON into MotionK spec v1 (P15).

No dependencies beyond numpy; USD files are read with `usd-core` when it is installed (see `usd_stage.py`). Every imported document passes `motiontrack.spec.validate(doc)`.
"""
import base64
import json
import math
import os
import re
import warnings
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


def _import_gltf_zoom(doc, gltf, bufs, names, ch, samplers, prov):
    """KHR_animation_pointer on a camera's yfov -> a `focal_length` channel. Returns its last time in seconds."""
    pointer = (ch['target'].get('extensions') or {}).get('KHR_animation_pointer', {}).get('pointer', '')
    m = re.fullmatch(r'/cameras/(\d+)/perspective/yfov', pointer)
    if not m:
        warnings.warn(f'glTF animates {pointer or "an unnamed property"}, which is not imported')
        return 0.0
    cam, samp = int(m.group(1)), samplers[ch['sampler']]
    t, yfov = (np.asarray(_read_gltf_accessor(gltf, bufs, samp[k]), np.float64) for k in ('input', 'output'))
    if samp.get('interpolation') == 'CUBICSPLINE':               # in-tangent, value, out-tangent
        yfov = yfov[1::3]
    last = 0.0
    for idx, node in enumerate(gltf.get('nodes', ())):
        if node.get('camera') != cam or not len(t):
            continue
        lens = doc['entities'][names[idx]]['lens']
        w_px, h_px = lens['image_px']
        # glTF knows angles only: without a stated sensor, millimetres are those of one 36 mm wide
        sensor = (gltf['cameras'][cam].get('extras') or {}).get('sensor_mm') or [36.0, 36.0 * h_px / w_px]
        lens.update(sensor_mm=[float(x) for x in sensor], focal_length_mm=lens['fy'] * float(sensor[1]) / h_px)
        doc['channels'].append({
            'id': f'{names[idx]}.focal_length', 'target': names[idx], 'property': 'focal_length', 'type': 'scalar', 'unit': 'mm',
            'samples': {'t': t.copy(), 'v': 0.5 * float(sensor[1]) / np.tan(0.5 * yfov)}, 'provenance': dict(prov)})
        last = float(t[-1])
    return last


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
            if path == 'pointer':
                max_t = max(max_t, _import_gltf_zoom(doc, gltf, bufs, names, ch, samplers, prov))
                continue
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


# ---------------------------------------------------------------------- USD importer
# Row-vector rotation from a Z-up world to the spec's Y-up world: (x, y, z) -> (x, z, -y)
_Z_UP_TO_Y_UP = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]])


def _split_linear(A, hint):
    """3x3 column-vector matrix -> (rotation, scale (3,)), or None if it is sheared.

    A mirrored matrix gets a negative X scale. Axes scaled to zero have no direction of their own and take it from
    `hint`, the rotation of the previous sample."""
    s = np.linalg.norm(A, axis=0)
    known = [i for i in range(3) if s[i] > 1e-9]
    if np.linalg.det(A) < 0:
        s[0] = -s[0]
    R = np.zeros((3, 3))
    for i in known:
        R[:, i] = A[:, i] / s[i]
    G = R[:, known].T @ R[:, known]
    if np.abs(G - np.eye(len(known))).max(initial=0.0) > 1e-5:
        return None
    if len(known) < 3:
        done = list(known)
        for i in range(3):
            if i in known:
                continue
            for c in [hint[:, i]] + list(np.eye(3)):
                c = c - R[:, done] @ (R[:, done].T @ c)
                if np.linalg.norm(c) > 1e-3:
                    break
            R[:, i] = c / np.linalg.norm(c)
            done.append(i)
        if np.linalg.det(R) < 0:
            R[:, done[-1]] *= -1
    return R, s


def _usd_times(times, stage):
    """Time codes to sample: every authored one, plus the whole frames in any longer gap (USD interpolates Euler
    angles and matrices there, which no quaternion curve between two far-apart samples would reproduce)."""
    step = stage.time_codes_per_second / stage.fps
    out = list(times)
    for a, b in zip(times, times[1:]):
        if b - a > step * (1 + 1e-6):
            k0, k1 = (a - stage.start) / step, (b - stage.start) / step
            out += [stage.start + k * step for k in range(math.floor(k0 + 1e-6) + 1, math.ceil(k1 - 1e-6))]
    return sorted(out)


def _usd_entities(stage):
    """Choose what counts as a thing that moves. Returns [(prim that carries the pose, prim, kind)].

    Programs wrap one object in several prims (Blender: Xform "cam" > Camera "cam"; Xform "part" > Mesh "Cube").
    A camera, light or mesh without a transform of its own is folded into the Xform that moves it."""
    from .usd_stage import GEOMETRY, LIGHTS, XFORMABLE
    kids = {}
    for p in stage.prims:
        kids.setdefault(p.parent, []).append(p)
    fold = {}                                                    # Xform -> the prim it carries
    for p in stage.prims:
        up = p.parent
        if p.has_ops or up is None or up.type != 'Xform' or not up.has_ops:
            continue
        if p.type in GEOMETRY:
            fold.setdefault(up, p)
        elif p.type == 'Camera' or p.type in LIGHTS:
            if sum(k.type in XFORMABLE for k in kids[up]) == 1:
                fold[up] = p
    chosen, holds_entity = [], set()
    for p in reversed(stage.prims):                              # children before parents
        if p.type == 'Camera' or p.type in LIGHTS or p.type in GEOMETRY:
            if p.parent in fold and not p.has_ops and (p.type in GEOMETRY or fold[p.parent] is p):
                continue
            what, kind = p, 'camera' if p.type == 'Camera' else 'light' if p.type in LIGHTS else 'object3d'
        elif p.type in ('Xform', 'SkelRoot'):
            what = fold.get(p, p)
            if what.type == 'Camera' or what.type in LIGHTS:
                kind = 'camera' if what.type == 'Camera' else 'light'
            elif p in fold or p not in holds_entity:
                kind = 'object3d'
            elif p.has_ops:
                kind = 'group'
            else:                                                # a plain folder, such as Blender's "root"
                what = None
        else:
            what = None
        if what is not None:
            chosen.append((p, what, kind))
        if (what is not None or p in holds_entity) and p.parent is not None:
            holds_entity.add(p.parent)
    return chosen[::-1]


def _usd_lens(cam, stage):
    """Camera attributes -> (lens dict, focal length samples or None). USD states focal length and apertures in
    tenths of a scene unit, so millimetres = value * metersPerUnit * 100."""
    def value(name, default, tc):
        return float(np.ravel(cam.attrs[name][1](tc))[0]) if name in cam.attrs else default

    mm = stage.meters_per_unit * 100.0
    times = sorted(set(t for a in ('focalLength', 'horizontalAperture') if a in cam.attrs for t in cam.attrs[a][0]))
    t0 = times[0] if times else stage.start
    focal, hap, vap = value('focalLength', 50.0, t0), value('horizontalAperture', 20.955, t0), value('verticalAperture', 15.2908, t0)
    if min(focal, hap, vap) <= 0:
        raise ValueError(f'{cam.path}: focal length and apertures must be positive')
    w_px = 1920                                                  # USD cameras carry no resolution
    h_px = int(round(w_px * vap / hap))
    lens = {
        'projection': 'orthographic' if 'projection' in cam.attrs and str(cam.attrs['projection'][1](t0)) == 'orthographic'
        else 'perspective',
        'image_px': [w_px, h_px], 'fx': focal * w_px / hap, 'fy': focal * h_px / vap,
        'cx': w_px * (0.5 - value('horizontalApertureOffset', 0.0, t0) / hap) - 0.5,
        'cy': h_px * (0.5 + value('verticalApertureOffset', 0.0, t0) / vap) - 0.5,
        'focal_length_mm': focal * mm, 'sensor_mm': [hap * mm, vap * mm],
    }
    if 'clippingRange' in cam.attrs:
        near, far = (float(x) * stage.meters_per_unit for x in cam.attrs['clippingRange'][1](t0))
        lens.update(near=near, far=far)
    zoom = None
    if len(times) > 1:
        tcs = _usd_times(times, stage)
        # a changing aperture zooms too: express it as focal length on the first frame's sensor
        v = np.array([value('focalLength', 50.0, t) * hap / value('horizontalAperture', 20.955, t) * mm for t in tcs])
        if np.ptp(v) > 1e-6 * v[0]:
            zoom = tcs, v
    return lens, zoom


def from_usda(path_or_text, backend=None):
    """Import a USD stage into spec v1: a file path (`.usda`, and with usd-core also `.usdc` / `.usdz`) or USD text.

    Every moving prim becomes one entity whose channels hold its world pose, with all parent transforms applied, in
    the spec's space: metres, Y up. All lengths are converted, so points read from the file's own meshes need the
    same factor (`ref.meters_per_unit`); a mesh keeps its own axes. `backend` is 'pxr', 'text' or None (pxr if
    installed). Raises `UsdReadError` rather than guess when the file holds something that cannot be read."""
    from .rigid import quat_from_matrix, continuous
    from .usd_stage import open_stage
    stage = open_stage(path_or_text, backend)
    is_file = os.path.isfile(str(path_or_text)[:4096]) if '\n' not in str(path_or_text) else False
    tcps, mpu = stage.time_codes_per_second, stage.meters_per_unit
    if stage.up_axis not in ('Y', 'Z'):
        raise ValueError(f'upAxis {stage.up_axis!r} is not Y or Z')
    turn = _Z_UP_TO_Y_UP if stage.up_axis == 'Z' else np.eye(3)

    doc = new_doc(generator='USD', rate=stage.fps,
                  source={'kind': 'file', 'uri': os.path.basename(str(path_or_text))} if is_file else {'kind': 'file'})
    doc['clock']['frame_offset'] = stage.start * stage.fps / tcps
    doc['spaces'] = {'world': {'kind': 'world3d', 'up_axis': 'Y', 'meters_per_unit': 1.0}}
    prov = {'origin': 'declared', 'method': f'imported from USD ({stage.backend} reader)'}
    max_t = max(0.0, (stage.end - stage.start) / tcps)

    def add(name, prop, typ, unit, t, v):
        doc['channels'].append({'id': f'{name}.{prop}', 'target': name, 'property': prop, 'type': typ, 'unit': unit,
                                'samples': {'t': t.copy(), 'v': np.asarray(v, np.float64).reshape(-1)},
                                'provenance': dict(prov)})

    for prim, what, kind in _usd_entities(stage):
        name, k = prim.name, 1
        while name in doc['entities']:
            name, k = f'{prim.name}_{k}', k + 1
        ent = {'kind': kind, 'space': 'world', 'name': name, 'ref': {'usd': what.path, 'meters_per_unit': mpu}}
        doc['entities'][name] = ent
        if kind == 'camera':
            ent['lens'], zoom = _usd_lens(what, stage)
            if zoom:
                t = (np.array(zoom[0]) - stage.start) / tcps
                add(name, 'focal_length', 'scalar', 'mm', t, zoom[1])
                max_t = max(max_t, float(t[-1]))
        chain = list(prim.chain())
        if not any(p.has_ops for p in chain):
            continue
        times = prim.world_times()
        if len(times) > 1:
            times = _usd_times(times, stage)
            t = (np.array(times) - stage.start) / tcps
            max_t = max(max_t, float(t[-1]))
        else:
            times, t = times or [stage.start], np.array([0.0])
        # rows -> turn the world upright, then column-vector linear part
        worlds = [prim.world(tc) for tc in times]
        pos = np.array([M[3, :3] * mpu @ turn for M in worlds])
        lin = [(M[:3, :3] @ turn).T for M in worlds]
        if not (np.isfinite(pos).all() and np.isfinite(lin).all()):
            raise ValueError(f'{prim.path}: transform is not finite')
        rots, scales, hint = [], [], np.eye(3)
        for A in lin:
            parts = _split_linear(A, hint)
            if parts is None:
                break
            hint = parts[0]
            rots.append(quat_from_matrix(parts[0]))
            scales.append(parts[1])
        if len(rots) < len(lin):
            warnings.warn(f'{prim.path} is sheared, so it has no exact translation/rotation/scale; stored as a matrix channel')
            M = np.tile(np.eye(4), (len(lin), 1, 1))
            M[:, :3, :3], M[:, :3, 3] = lin, pos
            add(name, 'matrix', 'mat4', '1', t, M)
            continue
        add(name, 'translation', 'vec3', 'm', t, pos)
        add(name, 'rotation', 'quat', '1', t, continuous(rots))
        if kind != 'camera' or np.abs(np.array(scales) - 1).max() > 1e-5:
            add(name, 'scale', 'vec3', '1', t, scales)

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
