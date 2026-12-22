"""Export MotionK spec v1 documents to glTF 2.0 (.gltf, embedded buffer or sidecar .bin) (P14).

Handles:
  - `object3d` entities -> glTF nodes with `translation`, `rotation` ([x, y, z, w]), `scale`
  - `camera` entities   -> glTF perspective camera + node (OpenGL -Z forward, Y up)
  - Dense `samples` and fitted `curve` keys (sampled cleanly at the document's clock rate)
  - Parent hierarchy (`parent` field on entities)

Zero external dependencies beyond numpy.
"""
import base64
import json
import math
import os
import warnings
import struct

import numpy as np

from ..spec.curves import eval_keys
from ..spec.io import arr


def _sample_channel(ch, doc, default_t):
    """Return (times (N,), values (N, W)) float32 arrays for a channel."""
    s = ch.get('samples')
    if isinstance(s, dict) and 't' in s and 'v' in s:
        t = arr(s['t'])
        v = arr(s['v'])
        w = {'scalar': 1, 'vec2': 2, 'vec3': 3, 'vec4': 4, 'quat': 4}.get(ch['type'], 1)
        v = v.reshape(-1, w)
        ok = np.isfinite(t) & np.all(np.isfinite(v), axis=1)
        return t[ok].astype(np.float32), v[ok].astype(np.float32)

    cv = ch.get('curve')
    if isinstance(cv, dict) and cv.get('keys'):
        keys = cv['keys']
        t0, t1 = float(keys[0]['t']), float(keys[-1]['t'])
        if default_t is not None and len(default_t) > 0:
            t = default_t[(default_t >= t0 - 1e-9) & (default_t <= t1 + 1e-9)]
            if len(t) == 0:
                t = np.array([t0, t1], dtype=np.float64)
        else:
            rate = doc['clock']['rate']
            fps = float(rate['num']) / float(rate['den'])
            n = max(2, int(round((t1 - t0) * fps)) + 1)
            t = np.linspace(t0, t1, n, dtype=np.float64)
        y = eval_keys(keys, t, ch['type'], doc.get('tokens'))
        if y.ndim == 1:
            y = y[:, None]
        return t.astype(np.float32), y.astype(np.float32)

    return None, None


class _BufferBuilder:
    def __init__(self):
        self.data = bytearray()
        self.views = []
        self.accessors = []

    def add(self, array, acc_type, component_type=5126):
        """Append contiguous float32 array with 4-byte alignment; return accessor index."""
        a = np.ascontiguousarray(array, dtype='<f4')
        while len(self.data) % 4 != 0:
            self.data.append(0)
        offset = len(self.data)
        raw = a.tobytes()
        self.data.extend(raw)

        bv_idx = len(self.views)
        self.views.append({
            'buffer': 0,
            'byteOffset': offset,
            'byteLength': len(raw),
        })

        if a.ndim == 1:
            mn = [float(a.min())] if len(a) else [0.0]
            mx = [float(a.max())] if len(a) else [0.0]
            count = int(len(a))
        else:
            mn = [float(v) for v in a.min(axis=0)] if len(a) else [0.0] * a.shape[1]
            mx = [float(v) for v in a.max(axis=0)] if len(a) else [0.0] * a.shape[1]
            count = int(a.shape[0])

        acc_idx = len(self.accessors)
        self.accessors.append({
            'bufferView': bv_idx,
            'componentType': component_type,
            'count': count,
            'type': acc_type,
            'min': mn,
            'max': mx,
        })
        return acc_idx


def _default_times(doc):
    rate = doc['clock']['rate']
    fps = float(rate['num']) / float(rate['den'])
    dur = float(doc['clock'].get('duration', 0.0))
    if dur <= 0.0:
        return None
    n = max(2, int(round(dur * fps)) + 1)
    return np.linspace(0.0, dur, n, dtype=np.float64)


def to_gltf(doc, embed_buffer=True, bin_uri=None):
    """Convert a MotionK spec v1 dict to a glTF 2.0 dict (and optional raw bin bytes)."""
    entities = doc.get('entities', {})
    nodes = []
    node_idx = {}
    cameras = []
    children_map = {}

    for name, ent in entities.items():
        if ent.get('kind') not in ('object3d', 'camera'):
            continue
        node = {'name': ent.get('name', name)}
        if ent.get('kind') == 'camera':
            lens = ent.get('lens') or {}
            img_px = lens.get('image_px') or [1920, 1080]
            w_px, h_px = float(img_px[0]), float(img_px[1])
            fy = float(lens.get('fy', h_px))
            yfov = 2.0 * math.atan(0.5 * h_px / max(fy, 1e-6))
            cam_idx = len(cameras)
            cameras.append({
                'name': ent.get('name', name),
                'type': 'perspective',
                'perspective': {
                    'aspectRatio': w_px / max(h_px, 1e-6),
                    'yfov': yfov,
                    'znear': float(lens.get('near', 0.01)),
                    'zfar': float(lens.get('far', 1000.0)),
                },
            })
            node['camera'] = cam_idx
        node_idx[name] = len(nodes)
        nodes.append(node)
        parent = ent.get('parent')
        if parent:
            children_map.setdefault(parent, []).append(name)

    # Wire parent -> children
    roots = []
    for name, idx in node_idx.items():
        kids = [node_idx[k] for k in children_map.get(name, []) if k in node_idx]
        if kids:
            nodes[idx]['children'] = kids
        parent = entities[name].get('parent')
        if not parent or parent not in node_idx:
            roots.append(idx)

    # Build animation channels & binary buffer
    buf = _BufferBuilder()
    default_t = _default_times(doc)
    samplers = []
    anim_channels = []
    time_acc_cache = {}

    for ch in doc.get('channels', ()):
        target = ch.get('target')
        if target not in node_idx:
            continue
        prop = ch.get('property')
        if prop == 'matrix':
            warnings.warn(f'{target}: glTF cannot animate a sheared matrix, so its motion is not exported')
        if prop not in ('translation', 'rotation', 'scale'):
            continue
        t, v = _sample_channel(ch, doc, default_t)
        if t is None or len(t) == 0:
            continue

        # Convert scalar uniform scale -> vec3 for glTF
        if prop == 'scale' and v.shape[1] == 1:
            v = np.repeat(v, 3, axis=1)

        # Single-sample static channel -> write directly on the node TRS
        if len(t) == 1:
            nodes[node_idx[target]][prop] = [float(x) for x in v[0]]
            continue

        # Ensure unit quaternions for glTF rotation
        if prop == 'rotation':
            norms = np.linalg.norm(v, axis=1, keepdims=True)
            v = np.where(norms > 1e-12, v / np.maximum(norms, 1e-12), np.array([0, 0, 0, 1], np.float32))

        t_key = t.tobytes()
        if t_key in time_acc_cache:
            in_acc = time_acc_cache[t_key]
        else:
            in_acc = buf.add(t, 'SCALAR')
            time_acc_cache[t_key] = in_acc

        out_type = 'VEC4' if prop == 'rotation' else 'VEC3'
        out_acc = buf.add(v, out_type)
        samp_idx = len(samplers)
        samplers.append({
            'input': in_acc,
            'output': out_acc,
            'interpolation': 'LINEAR',
        })
        anim_channels.append({
            'sampler': samp_idx,
            'target': {'node': node_idx[target], 'path': prop},
        })

    gltf = {
        'asset': {
            'version': '2.0',
            'generator': doc.get('asset', {}).get('generator', 'MotionK'),
        },
        'scene': 0,
        'scenes': [{'name': 'MotionK', 'nodes': roots}],
        'nodes': nodes,
    }
    if cameras:
        gltf['cameras'] = cameras
    if anim_channels:
        gltf['animations'] = [{
            'name': 'MotionK',
            'samplers': samplers,
            'channels': anim_channels,
        }]
    raw_bin = bytes(buf.data)
    if raw_bin:
        if embed_buffer:
            b64 = base64.b64encode(raw_bin).decode('ascii')
            gltf['buffers'] = [{'byteLength': len(raw_bin), 'uri': f'data:application/octet-stream;base64,{b64}'}]
        else:
            gltf['buffers'] = [{'byteLength': len(raw_bin), 'uri': bin_uri or 'motion.bin'}]
        gltf['bufferViews'] = buf.views
        gltf['accessors'] = buf.accessors
    return gltf, raw_bin


def export_gltf(doc, path, embed_buffer=True):
    """Write a glTF 2.0 file to `path` (and sidecar .bin if embed_buffer=False)."""
    path = os.path.abspath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    bin_name = os.path.splitext(os.path.basename(path))[0] + '.bin'
    gltf, raw_bin = to_gltf(doc, embed_buffer=embed_buffer, bin_uri=bin_name)
    if not embed_buffer and raw_bin:
        with open(os.path.join(os.path.dirname(path), bin_name), 'wb') as fh:
            fh.write(raw_bin)
    with open(path, 'w', encoding='utf-8') as fh:
        json.dump(gltf, fh, indent=2)
    return path
