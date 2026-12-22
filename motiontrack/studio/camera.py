"""Camera tracking as a Studio job: footage in, a take the page can draw out, and the camera as a USD file."""
import math
import os

import numpy as np

SHOW = 1200           # points sent to the page: enough to see, few enough to scrub


def _used(tracks, boxes, frames, H, W):
    """(tracks outside every ignored box, mask of where new ones may start)."""
    keep, mask = np.ones(len(tracks), bool), np.ones((H, W), bool)
    for b in boxes:
        x0, y0, x1, y1 = b['box']
        mask[max(0, int(y0)):int(y1) + 1, max(0, int(x0)):int(x1) + 1] = False
        p = tracks[:, frames.index(b['frame'])] if len(tracks) else np.zeros((0, 2))
        keep &= ~((p[:, 0] >= x0) & (p[:, 0] <= x1) & (p[:, 1] >= y0) & (p[:, 1] <= y1))
    return keep, mask


def make_take(sol, tracks, frames, fps, scale_note=''):
    """The solve as the page draws it. Points: the ones seen longest, spread over the picture."""
    from ..camtrack.sfm import _spread, _visible
    W, H, lens, R, t, X = sol['W'], sol['H'], sol['lens'], sol['R_wc'], sol['t_wc'], sol['points']
    nodal, F = sol['mode'] == 'nodal', len(frames)
    good = np.nonzero(np.isfinite(X).all(1))[0]
    vis = _visible(tracks[good])
    per, pick = 160, np.arange(len(good))
    while len(pick) > SHOW and per > 4:
        pick, per = _spread(tracks[good], vis, list(range(0, F, max(1, F // 12))), per), int(per * 0.8)
    pts = []
    for i in good[pick[:SHOW]]:
        seen = np.nonzero(np.isfinite(tracks[i, :, 0]))[0]
        pts.append(dict(X=[round(float(v), 5) for v in X[i]], at=[int(c) for c in seen],
                        uv=[round(float(v), 2) for v in tracks[i, seen].ravel()]))
    mm = lambda f: round(float(f) / W * 36.0, 1)
    err = sol['per_frame_px']
    num = lambda a: [None if not np.isfinite(v) else round(float(v), 6) for v in np.ravel(a)]
    C = np.full((F, 3), np.nan) if nodal else -np.einsum('fji,fj->fi', R, t)
    corner = np.zeros((1, 2)) + lens.centre - [W / 2, H / 2]
    bend = float(np.linalg.norm(lens.distort(corner) - corner) / math.hypot(W / 2, H / 2))
    take = dict(kind='camera', frames=frames, fps=fps, W=W, H=H, mode='tripod' if nodal else 'moving',
                f=float(lens.f), cx=float(lens.K[0, 2]), cy=float(lens.K[1, 2]), k1=float(lens.k1), k2=float(lens.k2),
                R=[num(r) for r in R], t=[num(v) for v in t], C=[num(c) for c in C], px=num(err),
                lens_mm=mm(sol['focal']), lens_source=sol['focal_source'],
                lens_sigma_pct=None if sol['focal_sigma_pct'] is None else round(float(sol['focal_sigma_pct']), 2),
                lens_rivals_mm=[mm(f) for f in sol['focal_rivals']], median_px=round(float(sol['median_px']), 3),
                solved=int(sol['n_registered']), n_points=int(sol['n_points']), scale=scale_note, points=pts,
                follow_pct=round(100 * sol['follow']), bend_pct=round(100 * bend, 1))
    take['doubts'] = doubts(take)
    return take


def doubts(take):
    """Signs that the camera may be wrong however small its error, in words for the person looking at it. The error only
    speaks for the points that fit: a wrong lens or a move taken for a tripod can fit many of them well."""
    out = []
    if take['follow_pct'] < 85:
        out.append(f"{100 - take['follow_pct']}% of the points do not follow this camera. Fine if people or things move in the shot. "
                   'If nothing does, the camera is probably wrong.')
    if take['bend_pct'] > 1.5 and take['lens_mm'] > 60 and take['lens_source'] != 'given':
        out.append(f"A {take['lens_mm']:g} mm lens that bends the picture this much is unlikely. Type in the real lens if you know it.")
    return out


def verdict(take):
    """Short plain facts for the agent: what came out, and what is worth asking the person about."""
    look = list(take.get('doubts') or [])
    n, F = take['solved'], len(take['frames'])
    if n < F:
        bad = [f for f, p in zip(take['frames'], take['px']) if p is None]
        look.append(f'{F - n} of {F} frames have no camera: {bad[:12]}')
    if take['lens_source'] == 'inferred':
        look.append(f"the footage does not settle the lens: {take['lens_mm']} mm fits best"
                    + (f", {', '.join(str(m) for m in take['lens_rivals_mm'])} mm nearly as well" if take['lens_rivals_mm'] else '')
                    + '; ask the person if they know it')
    if take['median_px'] > 1:
        look.append(f"loose fit ({take['median_px']} px): something may be moving on its own; ask for areas to ignore")
    worst = [(p, f) for f, p in zip(take['frames'], take['px']) if p is not None and p > 3 * max(take['median_px'], 0.2)]
    if worst:
        look.append(f'weakest frames: {[f for _, f in sorted(worst, reverse=True)[:6]]}')
    return dict(take=take.get('take'), camera=take['mode'], lens_mm=take['lens_mm'], lens=take['lens_source'],
                error_px=take['median_px'], frames_solved=f'{n}/{F}', points=take['n_points'], check=look or ['nothing stands out'])


def run(s, lens_mm=None):
    """Track the session's footage and add the result to it."""
    from ..camtrack import align_world, features, focal_of_lens, solve_camera
    m, steer = s.meta, s.steer()
    lens_mm = lens_mm or steer['lens_mm']
    say = lambda text, frac: s.add('motionk', 'progress', text=text, frac=round(frac, 2))
    say('Reading the footage', 0.02)
    grays = s.grays()
    H, W = grays[0].shape
    _, mask = _used(np.zeros((0, len(grays), 2)), steer['ignore'], m['frames'], H, W)
    say(f'Following points through {len(grays)} frames', 0.08)
    tracks = features.klt_tracks(grays, mask=mask, log=lambda *a: None)
    tracks = tracks[_used(tracks, steer['ignore'], m['frames'], H, W)[0]]
    if len(tracks) < 30:
        raise RuntimeError(f'only {len(tracks)} points could be followed: too little texture, or too much is ignored')
    say(f'Solving the camera from {len(tracks)} points', 0.35)
    seen = [0]

    def log(line):
        seen[0] += 1
        if seen[0] % 3 == 1:
            say('Solving the camera', min(0.92, 0.35 + 0.04 * seen[0]))

    sol = solve_camera(tracks, W, H, focal=focal_of_lens(lens_mm, 36.0, W) if lens_mm else None, log=log)
    sol = align_world(sol, scene_depth=5.0 if sol['mode'] != 'nodal' else None)
    take = make_take(sol, tracks, m['frames'], m['source']['fps'], sol['scale_source'])
    take['ignored'] = steer['ignore']
    take['take'] = s.add_take(take)
    s.add('motionk', 'result', **verdict(take))
    return take


def write_usd(take, path):
    """The camera as a USD file: Houdini, Blender, Maya and Unreal read it without any rotation-order guessing.
    Metres are not measured unless a real distance was given. The lens's bend is stored as custom data."""
    W, H = take['W'], take['H']
    flip = np.diag([1.0, -1.0, -1.0])
    # USD keeps lens sizes in tenths of a scene unit; the unit here is a metre, so 1 mm is written as 0.01
    lines, aperture = [], 36.0 / 100
    for f, R, t in zip(take['frames'], take['R'], take['t']):
        if R[0] is None:
            continue
        R, t = np.array(R).reshape(3, 3), np.array(t)
        rows = flip @ R                               # camera axes in the world, one per row (USD is row-vector)
        c = -R.T @ t
        m = ', '.join('(' + ', '.join(f'{v:.9g}' for v in r) + f', {w})' for r, w in
                      ((rows[0], 0), (rows[1], 0), (rows[2], 0), (c, 1)))
        lines.append(f'            {f}: ({m}),')
    if not lines:
        raise ValueError('this take has no solved frames')
    text = f'''#usda 1.0
(
    defaultPrim = "MotionK"
    metersPerUnit = 1
    upAxis = "Y"
    startTimeCode = {take['frames'][0]}
    endTimeCode = {take['frames'][-1]}
    timeCodesPerSecond = {take['fps']:g}
    framesPerSecond = {take['fps']:g}
)

def Xform "MotionK"
{{
    def Camera "camera" (
        customData = {{
            double k1 = {take['k1']:.9g}
            double k2 = {take['k2']:.9g}
            string scale = "{take['scale']}"
        }}
    )
    {{
        float2 clippingRange = (0.01, 10000)
        float focalLength = {take['f'] / W * aperture:.9g}
        float horizontalAperture = {aperture:.9g}
        float verticalAperture = {aperture * H / W:.9g}
        token projection = "perspective"
        matrix4d xformOp:transform.timeSamples = {{
{chr(10).join(lines)}
        }}
        uniform token[] xformOpOrder = ["xformOp:transform"]
    }}

    def Points "points"
    {{
        point3f[] points = [{', '.join('(' + ', '.join(f'{v:.5g}' for v in p['X']) + ')' for p in take['points']) if take['mode'] != 'tripod' else ''}]
        float[] widths = [{', '.join(['0.02'] * len(take['points'])) if take['mode'] != 'tripod' else ''}]
    }}
}}
'''
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)
    return path


def project(take, i, X):
    """World points (N, 3) -> pixels in frame index i, with the lens's bend."""
    R, t = np.array(take['R'][i], float).reshape(3, 3), np.array(take['t'][i], float)
    P = np.asarray(X, float) @ R.T + (0 if take['mode'] == 'tripod' else t)
    x = P[:, :2] / P[:, 2:]
    r2 = (x ** 2).sum(1, keepdims=True)
    x = x * (1 + take['k1'] * r2 + take['k2'] * r2 ** 2) * take['f'] + [take['cx'], take['cy']]
    x[P[:, 2] <= 0] = math.nan
    return x
