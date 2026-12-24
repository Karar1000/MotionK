"""The path of every single point of a WebGL canvas, as a point cloud for Houdini, Blender and other 3D programs.

Our copy of the page (`replica.py`) is played with the measured curves. For each frame the canvas's own vertex program
works out where its points go, and those positions are read back from the graphics card. Nothing is tracked in pictures.

  python -m motiontrack.web.dots page.html dots.usdc        (.usdc needs usd-core; .usda and .npz do not)"""
import argparse
import asyncio
import base64
import json
import os
import re
from pathlib import Path

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
FAINT = 1 / 255                     # a point that never gets brighter than this was never seen


async def _play(page, start, stop):
    from playwright.async_api import async_playwright

    from .recorder import _CHROMIUM_ARGS
    async with async_playwright() as p:
        b = await p.chromium.launch(headless=True, args=[a for a in _CHROMIUM_ARGS if 'begin-frame' not in a and 'deterministic' not in a])
        try:
            tab = await b.new_page()
            await tab.add_init_script(path=os.path.join(HERE, 'dots.js'))
            await tab.route(re.compile(r'^https?:'), lambda r: r.abort())          # the drawing needs nothing from the net
            await tab.goto(Path(page).resolve().as_uri(), wait_until='domcontentloaded')
            await tab.evaluate('() => window.__motionkReady')
            info = await tab.evaluate('() => window.__motionkInfo || null')
            if not info:
                raise ValueError('no canvas in this page can be played (a page made before this existed has to be recreated first)')
            out = []
            for f in range(start, min(info['frames'], stop or info['frames'])):
                out.append((f, await tab.evaluate(
                    't => { __motionkDots.on = true; __motionkSeek(t); __motionkDots.on = false; return __motionkDots.take(); }', f * info['dt'])))
            return info, out, await tab.evaluate('() => __motionkDots.problems')
        finally:
            await b.close()


def _unpack(d):
    a = np.frombuffer(base64.b64decode(d['data']), np.float32).reshape(d['n'], -1).astype(np.float64)
    got, k = {}, 0
    for name, n in d['vars']:
        got[name] = a[:, k:k + n]
        k += n
    return got


def _own_space(clip, own, size):
    """Is `own` the point's true 3D position? Only if one fixed, evenly scaled view of it gives exactly the picture,
    in every frame. Returns units per pixel, or None."""
    w = clip[..., 3:]
    ok = np.isfinite(clip).all(-1) & np.isfinite(own).all(-1) & (np.abs(w[..., 0]) > 1e-9)
    if ok.sum() < 8:
        return None
    px = (clip[..., :2] / np.where(w == 0, 1, w))[ok] * np.array(size) / 2
    X = own[ok]
    if np.ptp(X[:, 2]) < 1e-4:
        return None
    pick = np.linspace(0, len(X) - 1, min(len(X), 200000)).astype(int)
    A, *_ = np.linalg.lstsq(np.c_[X[pick], np.ones(len(pick))], px[pick], rcond=None)
    off = np.abs(np.c_[X, np.ones(len(X))] @ A - px).max()
    s = A[:3].T                                                    # 2 x 3: how x, y, z move a point on the screen
    k = s[0, 0]
    even = abs(k) > 1e-6 and np.abs(s - k * np.eye(2, 3)).max() < 2e-3 * abs(k)
    return 1 / k if even and k > 0 and off < 0.05 else None


def _layers(shots):
    """Follow each drawing from frame to frame. Drawings come and go and change places in the list, so one is
    continued by the drawing whose points are nearest to where they were."""
    layers, live = [], []
    for f, draws in shots:
        new, taken = [], set()
        for d in draws:
            v = _unpack(d)
            key = (d['canvas'], d['program'], d['first'], d['n'], json.dumps(d['vars']))
            p = v['gl_Position'][:, :2] / np.where(v['gl_Position'][:, 3:] == 0, 1, v['gl_Position'][:, 3:])
            new.append((key, v, p, d))
        pairs = sorted((float(np.median(np.linalg.norm(p - l['last'], axis=1))), i, j) for i, (key, _, p, _) in enumerate(new)
                       for j, l in enumerate(live) if l['key'] == key)
        to = {}
        for gap, i, j in pairs:
            if i not in to and j not in taken and gap < 0.1:
                to[i] = live[j]
                taken.add(j)
        now = []
        for i, (key, v, p, d) in enumerate(new):
            l = to.get(i)
            if l is None:
                l = dict(key=key, frames=[], v=[], P=[], size=d['size'])
                layers.append(l)
            l['frames'].append(f)
            l['v'].append(v)
            l['P'].append(d['P'])
            l['last'] = p
            now.append(l)
        if draws:
            live = now
    return layers


def _tidy(l):
    """One layer as arrays: P (frames, points, 3), size, colour, alpha, screen (px in the canvas), space."""
    stack = lambda k: np.stack([v[k] for v in l['v']])
    clip, names = stack('gl_Position'), {k: n for k, n in json.loads(l['key'][4])}
    w = np.where(clip[..., 3:] == 0, 1, clip[..., 3:])
    W, H = l['size']
    ndc = clip[..., :3] / w
    screen = np.stack([(ndc[..., 0] + 1) * W / 2, (1 - ndc[..., 1]) * H / 2], -1)
    size = stack('gl_PointSize')[..., 0] if 'gl_PointSize' in names else np.ones(clip.shape[:2])
    space, unit = 'screen', 0.01
    if all(P is not None and abs(np.linalg.det(np.reshape(P, (4, 4)))) > 1e-12 for P in l['P']):
        q = np.stack([c @ np.linalg.inv(np.reshape(P, (4, 4))) for c, P in zip(clip, l['P'])])      # row vectors, as WebGL stores it
        X, space = q[..., :3] / np.where(q[..., 3:] == 0, 1, q[..., 3:]), 'camera'
        unit = w[..., 0] / np.array([P[0] for P in l['P']])[:, None] * 2 / W                          # one pixel at that depth
    elif 'mk_own' in names and (k := _own_space(clip, stack('mk_own'), (W, H))):
        X, space, unit = stack('mk_own'), 'own', k
    if space == 'screen':
        X = np.stack([(screen[..., 0] - W / 2) * unit, (H / 2 - screen[..., 1]) * unit, np.zeros(screen.shape[:2])], -1)
    colour = next((stack(k)[..., :3] for k, n in names.items() if n >= 3 and re.search('colou?r', k, re.I)), None)
    alpha = next((stack(k)[..., 0] for k, n in names.items() if n == 1 and re.search('alpha|opacity', k, re.I)), None)
    if alpha is None:
        alpha = next((stack(k)[..., 3] for k, n in names.items() if n == 4 and re.search('colou?r', k, re.I)), None)
    good = np.isfinite(X).all((0, 2))
    if alpha is not None:
        good &= alpha.max(0) > FAINT
    cut = lambda a: None if a is None else a[:, good].astype(np.float32)
    return dict(canvas=l['key'][0], frames=np.array(l['frames']), P=cut(X), width=cut(size * unit), size=cut(size), colour=cut(colour), alpha=cut(alpha),
                screen=cut(screen), index=np.nonzero(good)[0], drawn=int(l['key'][3]), space=space)


def read(page, start=0, stop=None):
    """Every layer of points in a page made by `replica.py`: dict(fps, layers=[...], problems=[...])."""
    info, shots, problems = asyncio.run(_play(page, start, stop))
    layers = [t for t in map(_tidy, _layers(shots)) if t['P'].shape[1]]
    if not layers:
        raise ValueError('no canvas in this page draws points' + (f': {problems[0]}' if problems else ''))
    return dict(fps=round(1000 / info['dt'], 6), layers=layers, problems=problems)


def _usd(D, path):
    from pxr import Gf, Sdf, Usd, UsdGeom, Vt
    st = Usd.Stage.CreateNew(path)
    UsdGeom.SetStageUpAxis(st, UsdGeom.Tokens.y)
    UsdGeom.SetStageMetersPerUnit(st, 1)
    st.SetTimeCodesPerSecond(D['fps'])
    st.SetFramesPerSecond(D['fps'])
    st.SetStartTimeCode(int(min(l['frames'][0] for l in D['layers'])))
    st.SetEndTimeCode(int(max(l['frames'][-1] for l in D['layers'])))
    st.SetDefaultPrim(UsdGeom.Xform.Define(st, '/dots').GetPrim())
    first, last = st.GetStartTimeCode(), st.GetEndTimeCode()
    for n, l in enumerate(D['layers'], 1):
        g = UsdGeom.Points.Define(st, f'/dots/layer_{n}')
        g.CreateIdsAttr(Vt.Int64Array.FromNumpy(l['index'].astype(np.int64)))
        g.GetPrim().SetCustomDataByKey('motionk:space', l['space'])
        pos, wid, ext = g.CreatePointsAttr(), g.CreateWidthsAttr(), g.CreateExtentAttr()
        g.SetWidthsInterpolation(UsdGeom.Tokens.vertex)
        col = g.CreateDisplayColorPrimvar(UsdGeom.Tokens.vertex) if l['colour'] is not None else None
        opa = g.CreateDisplayOpacityPrimvar(UsdGeom.Tokens.vertex) if l['alpha'] is not None else None
        for i, f in enumerate(l['frames'].tolist()):
            pos.Set(Vt.Vec3fArray.FromNumpy(l['P'][i]), f)
            wid.Set(Vt.FloatArray.FromNumpy(l['width'][i]), f)
            r = float(l['width'][i].max()) / 2
            ext.Set(Vt.Vec3fArray([Gf.Vec3f(*(l['P'][i].min(0) - r).tolist()), Gf.Vec3f(*(l['P'][i].max(0) + r).tolist())]), f)
            if col:
                col.Set(Vt.Vec3fArray.FromNumpy(np.clip(l['colour'][i], 0, None)), f)
            if opa:
                opa.Set(Vt.FloatArray.FromNumpy(np.clip(l['alpha'][i], 0, 1)), f)
        vis = g.CreateVisibilityAttr()
        if l['frames'][0] > first or l['frames'][-1] < last:
            if l['frames'][0] > first:
                vis.Set(UsdGeom.Tokens.invisible, first)
            vis.Set(UsdGeom.Tokens.inherited, int(l['frames'][0]))
            if l['frames'][-1] < last:
                vis.Set(UsdGeom.Tokens.invisible, int(l['frames'][-1]) + 1)
    st.GetRootLayer().Save()


def _usda(D, path):
    """The same without usd-core: plain text, so large."""
    v3 = lambda a: '[' + ', '.join('(%.6g, %.6g, %.6g)' % tuple(r) for r in a.tolist()) + ']'
    v1 = lambda a: '[' + ', '.join('%.5g' % v for v in a.tolist()) + ']'
    first, last = min(l['frames'][0] for l in D['layers']), max(l['frames'][-1] for l in D['layers'])
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write(f'#usda 1.0\n(\n    defaultPrim = "dots"\n    upAxis = "Y"\n    metersPerUnit = 1\n    timeCodesPerSecond = {D["fps"]:g}\n'
                 f'    framesPerSecond = {D["fps"]:g}\n    startTimeCode = {first}\n    endTimeCode = {last}\n)\n\ndef Xform "dots"\n{{\n')
        for n, l in enumerate(D['layers'], 1):
            def block(head, rows, meta=''):
                fh.write(f'        {head}{meta}\n        {head}.timeSamples = {{\n' if meta else f'        {head}.timeSamples = {{\n')
                for f, r in zip(l['frames'].tolist(), rows):
                    fh.write(f'            {f}: {r},\n')
                fh.write('        }\n')
            vertex = ' (\n            interpolation = "vertex"\n        )'
            fh.write(f'    def Points "layer_{n}" (\n        customData = {{\n            dictionary motionk = {{\n                string space = "{l["space"]}"\n            }}\n        }}\n    )\n    {{\n')
            fh.write('        int64[] ids = [' + ', '.join(map(str, l['index'].tolist())) + ']\n')
            block('point3f[] points', map(v3, l['P']))
            block('float[] widths', map(v1, l['width']), vertex)
            if l['colour'] is not None:
                block('color3f[] primvars:displayColor', (v3(np.clip(c, 0, None)) for c in l['colour']), vertex)
            if l['alpha'] is not None:
                block('float[] primvars:displayOpacity', (v1(np.clip(a, 0, 1)) for a in l['alpha']), vertex)
            a, b = l['frames'][0], l['frames'][-1]
            if a > first or b < last:
                show = ([(first, 'invisible')] if a > first else []) + [(a, 'inherited')] + ([(b + 1, 'invisible')] if b < last else [])
                fh.write('        token visibility.timeSamples = {\n' + ''.join(f'            {f}: "{s}",\n' for f, s in show) + '        }\n')
            fh.write('    }\n')
        fh.write('}\n')


def can_usdc():
    try:
        import pxr  # noqa: F401
        return True
    except ImportError:
        return False


def write(D, path):
    """D from `read`. .usdc and .usda hold points for 3D programs, .npz the same as numpy arrays."""
    path, ext = os.path.abspath(path), os.path.splitext(path)[1].lower()
    if ext not in ('.usdc', '.usda', '.npz'):
        raise ValueError('write the points to a .usdc, .usda or .npz file')
    if ext == '.usdc' and not can_usdc():
        raise RuntimeError('writing .usdc needs usd-core (pip install usd-core); .usda and .npz work without it')
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        os.remove(path)
    if ext == '.npz':
        np.savez_compressed(path, fps=D['fps'], **{f'layer{n}_{k}': v for n, l in enumerate(D['layers'], 1) for k, v in l.items() if v is not None})
    else:
        (_usd if ext == '.usdc' else _usda)(D, path)
    return path


def summary(D):
    return [dict(layer=n, points=int(l['P'].shape[1]), frames=[int(l['frames'][0]), int(l['frames'][-1])],
                 space={'own': '3D', 'camera': '3D, seen from the camera', 'screen': 'flat: only where it was on the screen'}[l['space']])
            for n, l in enumerate(D['layers'], 1)]


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description='Write the path of every point of a recreated canvas.')
    ap.add_argument('page', help='page.html (or the exported index.html) of a recreated site')
    ap.add_argument('out', help='.usdc, .usda or .npz')
    o = ap.parse_args()
    D = read(o.page)
    write(D, o.out)
    print(*summary(D), sep='\n')
