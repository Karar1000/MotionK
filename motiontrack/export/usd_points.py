"""Export a world motion field (`motiontrack.flow`) to USD points with velocities (P22).

`UsdGeomPoints` with `velocities` is what Houdini and Blender read as a point cloud with a velocity attribute, ready to
drive particles, or to be turned into a velocity volume for smoke. Points the footage could not measure are left out,
so their number changes from frame to frame. The confidence comes along as `primvars:confidence`.

`.usda` needs nothing beyond numpy; `.usdc` (far smaller) needs `usd-core`.
"""
import os

import numpy as np

from .usd import _fmt, _prim_name


def _tuples(a):
    return '[' + ', '.join('(%.6g, %.6g, %.6g)' % tuple(r) for r in a.tolist()) + ']'


def to_usda_points(doc, name='flow_world', min_confidence=0.3):
    from ..flow import from_spec
    f = from_spec(doc, name)
    if f.x is None:
        raise ValueError(f'{name!r} is a field in pixels; use flow.lift to place it in the world first')
    codes = f.first_frame + f.t * f.fps
    keep = [(c >= min_confidence) & np.isfinite(x).all(-1) for c, x in zip(f.conf, f.x)]
    if not any(k.any() for k in keep):
        raise ValueError(f'no point of {name!r} reaches confidence {min_confidence}')
    gaps = np.linalg.norm(np.diff(f.x, axis=2), axis=-1)         # distance between neighbouring cells
    width = float(np.nanmedian(gaps)) if np.isfinite(gaps).any() else 0.01
    block = lambda head, rows: [f'    {head}.timeSamples = {{'] + [f'        {_fmt(c)}: {r},' for c, r in zip(codes, rows)] + ['    }']
    lines = ['#usda 1.0', '(', f'    defaultPrim = "{_prim_name(name)}"', '    upAxis = "Y"', '    metersPerUnit = 1',
             f'    timeCodesPerSecond = {_fmt(f.fps)}', f'    framesPerSecond = {_fmt(f.fps)}',
             f'    startTimeCode = {_fmt(codes[0])}', f'    endTimeCode = {_fmt(codes[-1])}', ')', '',
             f'def Points "{_prim_name(name)}"', '{']
    lines += block('point3f[] points', [_tuples(x[k]) for x, k in zip(f.x, keep)])
    lines += block('vector3f[] velocities', [_tuples(v[k]) for v, k in zip(f.v, keep)])
    lines += ['    float[] primvars:confidence (', '        interpolation = "vertex"', '    )']
    lines += block('float[] primvars:confidence', ['[' + ', '.join('%.3g' % c for c in cf[k]) + ']' for cf, k in zip(f.conf, keep)])
    lines += [f'    float[] widths = [{_fmt(width)}] (', '        interpolation = "constant"', '    )', '}', '']
    return '\n'.join(lines)


def export_usd_points(doc, path, name='flow_world', min_confidence=0.3):
    """Write the points to `path` (.usda, or .usdc with usd-core)."""
    path, ext = os.path.abspath(path), os.path.splitext(path)[1].lower()
    if ext not in ('.usda', '.usdc'):
        raise ValueError('write points to a .usda or .usdc file')
    text = to_usda_points(doc, name, min_confidence)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if ext == '.usda':
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write(text)
        return path
    try:
        from pxr import Sdf
    except ImportError:
        raise RuntimeError('writing .usdc needs usd-core (pip install usd-core); .usda works without it') from None
    layer = Sdf.Layer.CreateAnonymous('.usda')
    layer.ImportFromString(text)
    layer.Export(path)
    return path
