"""Write motion as an editable Fusion composition (DaVinci Resolve, Fusion Studio).

Nothing is baked: words stay live Text+ tools, shapes stay vector masks, and every key keeps the bezier it was given.
A CSS cubic-bezier between two keys and a Fusion spline segment are the same curve, so no fitting happens here.

Each layer gets a page called "MotionK" with its X and Y in pixels from the top left of the stage, scale, rotation,
opacity and blur. The camera is a page on the tool `Stage`. A layer's place on screen is an expression of the two, so a
person can move the camera or one layer without touching the other.

    c = Comp(1920, 1080, 60, 600, '#F7F7FB')
    c.camera(x=[(0, 960), (2, 1400)], ease=(.65, 0, .35, 1))
    c.text('Hello', 'Hello', 'Geist', 'Medium', 120, '#111', x=960, y=[(0, 600, OUT), (.5, 540)], o=[(0, 0), (.2, 1)])
    c.save('hello.comp')

A channel is a number, or keys (seconds, value, easing to the next key). An easing is (x1, y1, x2, y2), 'linear' or 'hold'.
`motiontrack.export.resolve` loads the file into DaVinci Resolve, renders it and checks what came out.
"""
import os

import numpy as np

from ..spec.curves import cubic_bezier

LINEAR3 = (1 / 3, 1 / 3, 2 / 3, 2 / 3)           # a straight line, as a bezier


def rgb(c):
    """'#rrggbb' or '#rrggbbaa' or a tuple -> (r, g, b, a) in 0..1."""
    if not isinstance(c, str):
        c = tuple(c)
        return c if len(c) == 4 else c + (1.0,)
    c = c.lstrip('#')
    if len(c) in (3, 4):
        c = ''.join(k * 2 for k in c)
    v = [int(c[i:i + 2], 16) / 255 for i in range(0, len(c), 2)]
    return tuple(v) if len(v) == 4 else (*v, 1.0)


def over(c):
    """The colour multiplied by its alpha, as Fusion's Background and Merge expect it (else a shadow turns into a pale glow)."""
    q = rgb(c)
    return (q[0] * q[3], q[1] * q[3], q[2] * q[3], q[3])


def _n(v):
    s = f'{float(v):.7f}'.rstrip('0').rstrip('.')
    return '0' if s in ('', '-0') else s


def _s(v):
    return '"' + str(v).replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n') + '"'


def is_keys(v):
    return isinstance(v, (list, tuple)) and len(v) > 0 and isinstance(v[0], (list, tuple))


def keys_of(v, ease=None):
    """Keys in order as (seconds, value, easing). A hold becomes a flat piece that ends just before the next key."""
    k = sorted(((float(q[0]), float(q[1]), q[2] if len(q) > 2 else ease) for q in v), key=lambda q: q[0])
    out = []
    for i, (t, a, e) in enumerate(k):
        if e == 'hold' and i < len(k) - 1:
            out.append((t, a, 'linear'))
            if abs(k[i + 1][1] - a) > 1e-9:
                out.append((max(t + 1e-6, k[i + 1][0] - 1e-4), a, 'linear'))
        else:
            out.append((t, a, e))
    return out


def value(v, t, ease=None):
    """What a channel is worth at `t` seconds: the plan that a render is checked against."""
    if not is_keys(v):
        return float(v)
    k = keys_of(v, ease)
    if t <= k[0][0]:
        return k[0][1]
    for (t0, a, e), (t1, b, _) in zip(k, k[1:]):
        if t <= t1:
            u = (t - t0) / (t1 - t0)
            return a + (b - a) * (u if e in (None, 'linear') else float(cubic_bezier(e, u)))
    return k[-1][1]


def even(points, n=None):
    """The same line with its points evenly spaced along it: a drawn line and a motion path then agree on 'half way'."""
    p = np.asarray(points, float)
    s = np.r_[0, np.cumsum(np.hypot(*np.diff(p, axis=0).T))]
    u = np.linspace(0, s[-1], n or max(len(p), 2))
    return [(float(a), float(b)) for a, b in zip(np.interp(u, s, p[:, 0]), np.interp(u, s, p[:, 1]))]


class Raw(str):
    """Text that goes into the file as it is."""


class Expr(str):
    """A Fusion expression."""


class Comp:
    def __init__(self, width, height, fps, frames, background='#ffffff', blur=0, shutter=180):
        self.w, self.h, self.fps, self.frames = int(width), int(height), float(fps), int(frames)
        self.blur, self.shutter = int(blur), shutter      # motion blur: samples (0 = off), shutter angle
        self.tools, self.x, self.names, self.paths, self.on_path = [], 0, set(), {}, {}
        self.plan, self.spans, self.rides = {}, {}, {}                     # (tool, control) -> channel; layer -> frames it is on
        r, g, b, a = rgb(background)
        self.stage = self.tool('Stage', 'Background', {
            'TopLeftRed': r, 'TopLeftGreen': g, 'TopLeftBlue': b, 'TopLeftAlpha': a}, page=[
            ('CamX', 'Camera X', self.w / 2), ('CamY', 'Camera Y', self.h / 2), ('CamZ', 'Camera zoom', 1.0)])
        self.top = 'Stage'                                 # what the next layer lies on

    # -------------------------------------------------------------- file format
    def spline(self, name, keys, ease=None):
        """Keys -> a BezierSpline tool. The handles are the easing's control points, in frames and values."""
        k = [(t * self.fps, v, e) for t, v, e in keys_of(keys, ease)]
        rows = []
        for i, (t, v, e) in enumerate(k):
            row = [_n(v)]
            if i:
                t0, v0, e0 = k[i - 1]
                e0 = LINEAR3 if e0 in (None, 'linear') else e0
                row.append(f'LH = {{ {_n(t - (1 - e0[2]) * (t - t0))}, {_n(v - (1 - e0[3]) * (v - v0))} }}')
            if i < len(k) - 1:
                t1, v1 = k[i + 1][:2]
                e = LINEAR3 if e in (None, 'linear') else e
                row.append(f'RH = {{ {_n(t + e[0] * (t1 - t))}, {_n(v + e[1] * (v1 - v))} }}')
            rows.append(f'\t\t\t\t[{_n(t)}] = {{ {", ".join(row)} }}')
        self._put(name, 'BezierSpline', f'\t\t\tSplineColor = {{ Red = 255, Green = 92, Blue = 60 }},\n\t\t\tCtrlWZoom = false,\n'
                                        f'\t\t\tKeyFrames = {{\n' + ',\n'.join(rows) + '\n\t\t\t}')
        return Raw(f'Input {{ SourceOp = {_s(name)}, Source = "Value", }}')

    def _put(self, name, kind, body):
        if name in self.names:
            raise ValueError(f'two tools are called {name}')
        self.names.add(name)
        self.tools.append(f'\t\t{name} = {kind} {{\n{body}\n\t\t}}')

    def _in(self, v):
        if isinstance(v, Raw):
            return str(v)
        if isinstance(v, Expr):
            return f'Input {{ Value = 0, Expression = {_s(v)}, }}'
        if isinstance(v, bool):
            return f'Input {{ Value = {int(v)}, }}'
        if isinstance(v, str):
            return f'Input {{ Value = {_s(v)}, }}'
        if isinstance(v, (tuple, list)):
            return f'Input {{ Value = {{ {", ".join(_n(q) for q in v)} }}, }}'
        return f'Input {{ Value = {_n(v)}, }}'

    def tool(self, name, kind, inputs, page=(), y=0, size=True, on=None):
        """One Fusion tool. `page` = [(id, label, value or keys)]: the controls on its MotionK page."""
        name = ''.join(ch if ch.isalnum() else '_' for ch in name)
        inp = {}
        if size:
            inp.update({'GlobalOut': self.frames - 1, 'Width': self.w, 'Height': self.h, 'UseFrameFormatSettings': 0})
        inp.update(inputs)
        ctl = []
        for cid, label, val, *ease in page:
            self.plan[name, cid] = (val, *(ease or [None]))
            inp[cid] = (self.spline(f'{name}_{cid}', val, *(ease or [None])) if is_keys(val) else val if isinstance(val, (Expr, Raw)) else float(val))
            ctl.append(f'\t\t\t\t{cid} = {{ LINKID_DataType = "Number", INPID_InputControl = "ScrewControl", LINKS_Name = '
                       f'{_s(label)}, INP_Default = 0, INP_MinScale = -2000, INP_MaxScale = 2000, ICS_ControlPage = "MotionK" }}')
        if name in self.on_path:
            inp['MKP'] = Raw(f'Input {{ SourceOp = "{self.on_path[name]}", Source = "Position", }}')
            ctl.append('\t\t\t\tMKP = { LINKID_DataType = "Point", INPID_InputControl = "OffsetControl", INPID_PreviewControl = '
                       '"CrosshairControl", LINKS_Name = "On path", ICS_ControlPage = "MotionK" }')
        body = '\t\t\tNameSet = true,\n\t\t\tInputs = {\n' + ',\n'.join(
            f'\t\t\t\t{k if k.isidentifier() else "[" + _s(k) + "]"} = {self._in(v)}' for k, v in inp.items()) + '\n\t\t\t},\n'
        body += f'\t\t\tViewInfo = OperatorInfo {{ Pos = {{ {self.x * 110}, {y * 33} }} }}'
        if on:
            body += f',\n\t\t\tEnabledRegion = TimeRegion {{ {{ Start = {on[0]}, End = {on[1]} }} }}'
        if ctl:
            body += ',\n\t\t\tUserControls = ordered() {\n' + ',\n'.join(ctl) + '\n\t\t\t}'
        self._put(name, kind, body)
        return name

    # -------------------------------------------------------------- stage
    def camera(self, x=None, y=None, zoom=None, ease=None):
        """Animate the camera: the stage point in the middle of the frame (pixels) and the zoom."""
        for cid, v in (('CamX', x), ('CamY', y), ('CamZ', zoom)):
            if v is None:
                continue
            i = next(k for k, t in enumerate(self.tools) if t.startswith('\t\tStage = '))
            a = self.tools[i].index(f'\t\t\t\t{cid} = Input')
            b = self.tools[i].index('\n', a)
            tail = ',' if self.tools[i][b - 1] == ',' else ''
            self.plan['Stage', cid] = (v, ease)
            new = self.spline(f'Stage_{cid}', v, ease) if is_keys(v) else self._in(v)
            self.tools[i] = self.tools[i][:a] + f'\t\t\t\t{cid} = {new}{tail}' + self.tools[i][b:]

    def _where(self, L, dx=0.0, dy=0.0):
        """Where layer L's point (dx, dy from its middle, in its own pixels) is on screen, as an expression."""
        sx = f'{L}.MKX' if not dx else f'({L}.MKX+({_n(dx)})*{L}.MKS)'
        sy = f'{L}.MKY' if not dy else f'({L}.MKY+({_n(dy)})*{L}.MKS)'
        return Expr(f'Point(0.5+({sx}-Stage.CamX)*Stage.CamZ/{self.w}, 0.5-({sy}-Stage.CamY)*Stage.CamZ/{self.h})')

    def _mb(self):
        return {'MotionBlur': 1, 'Quality': self.blur, 'ShutterAngle': self.shutter} if self.blur else {}

    @staticmethod
    def _page(x, y, s, r, o, b):
        return [('MKX', 'X (px)', x), ('MKY', 'Y (px)', y), ('MKS', 'Scale', s), ('MKR', 'Rotation (deg)', r),
                ('MKO', 'Opacity', o), ('MKB', 'Blur (px)', b)]

    def lay(self, name, src, o=None, b=False, blur=None, life=None):
        """Put a tool's picture on top of everything so far, with the layer's opacity and blur."""
        if b:
            blur = blur or f'{name}.MKB*Stage.CamZ'
            src = self.tool(name + '_soft', 'Blur', {
                'Filter': Raw('Input { Value = FuID { "Fast Gaussian" }, }'), 'XBlurSize': Expr(blur),
                'Input': Raw(f'Input {{ SourceOp = {_s(src)}, Source = "Output", }}')}, y=2, size=False)
        inp = {'Background': Raw(f'Input {{ SourceOp = {_s(self.top)}, Source = "Output", }}'),
               'Foreground': Raw(f'Input {{ SourceOp = {_s(src)}, Source = "Output", }}'),
               'Blend': Expr(f'{name}.MKO') if o is None else o, 'PerformDepthMerge': 0}
        self.top = self.tool(name + '_on', 'Merge', inp, y=4, size=False, on=self._life(life))
        self.x += 1
        self.spans[name] = self._life(life) or (0, self.frames - 1)
        return name

    # -------------------------------------------------------------- layers
    def _life(self, life):
        """Seconds a layer exists -> the merge is switched on only then, so Fusion skips the layer outside."""
        return life and (int(life[0] * self.fps), int(life[1] * self.fps + .999))

    def text(self, name, words, font, style, size, color, x=0, y=0, s=1, r=0, o=1, b=0, align='center', spacing=1.0,
             gradient_angle=0, life=None):
        """A live Text+ layer. `size` = font size in pixels; (x, y) = the left, middle or right of the line, at half the height of its capitals.
        `words` may be an `Expr`, for a number that follows another layer.
        `color` = one colour, or stops [(0, '#..'), (1, '#..')] for a gradient across the words."""
        inp = {'StyledText': words, 'Font': font, 'Style': style, 'CharacterSpacing': spacing,
               'Size': Expr(f'{_n(size * TEXT_SIZE)}*MKS*Stage.CamZ/{self.w}'),
               'VerticalJustificationNew': 3, 'HorizontalJustificationNew': 3,
               'VerticalTopCenterBottom': 0, 'HorizontalLeftCenterRight': {'left': -1, 'center': 0, 'right': 1}[align],
               'AngleZ': Expr('-MKR'), 'Center': None, **self._mb()}
        inp['Center'] = Expr(self._where(name).replace(f'{name}.', ''))
        if is_keys(color):
            stops = ', '.join(f'[{_n(t)}] = {{ {", ".join(_n(q) for q in rgb(c))} }}' for t, c in color)
            inp.update({'Type1': 2, 'ShadingGradient1': Raw(f'Input {{ Value = Gradient {{ Colors = {{ {stops} }} }}, }}'),
                        'ShadingMappingAngle1': gradient_angle, 'ShadingMappingLevel1': 0})
        else:
            q = rgb(color)
            inp.update({'Red1': q[0], 'Green1': q[1], 'Blue1': q[2], 'Alpha1': q[3]})
        self.tool(name, 'TextPlus', inp, self._page(x, y, s, r, o, b))
        return self.lay(name, name, b=is_keys(b) or isinstance(b, Expr) or b > 0, life=life)

    def _fill(self, color, angle=0):
        if not is_keys(color):
            q = over(color)
            return {'TopLeftRed': q[0], 'TopLeftGreen': q[1], 'TopLeftBlue': q[2], 'TopLeftAlpha': q[3]}
        stops = ', '.join(f'[{_n(t)}] = {{ {", ".join(_n(q) for q in over(c))} }}' for t, c in color)
        return {'Type': Raw('Input { Value = FuID { "Gradient" }, }'),
                'Gradient': Raw(f'Input {{ Value = Gradient {{ Colors = {{ {stops} }} }}, }}')}

    def box(self, name, w, h, radius, fill, x=0, y=0, s=1, r=0, o=1, b=0, line=None, line_width=2, shadow=None, across=(-.5, -.5, .5, .5),
            life=None):
        """A rounded box (a disc when radius >= half its size). w, h and radius can be keys.
        `fill` = colour or gradient stops running `across` (x0, y0, x1, y1 in parts of the box from its middle).
        `line` = border colour or stops. `shadow` = [(colour, dy, softness px, grow px), ...]."""
        L = name
        page = self._page(x, y, s, r, o, b) + [('MKW', 'Width (px)', w), ('MKH', 'Height (px)', h), ('MKC', 'Corner (px)', radius)]

        def mask(tag, grow=0.0, dy=0.0, soft=0.0, border=None):
            z = 'Stage.CamZ'
            g = _n(2 * grow)
            m = {'Center': self._where(L, 0, dy), 'Width': Expr(f'({L}.MKW+{g})*{L}.MKS*{z}/{self.w}'),
                 'Height': Expr(f'({L}.MKH+{g})*{L}.MKS*{z}/{self.h}'),
                 'CornerRadius': Expr(f'min(1, 2*({L}.MKC+{_n(grow)})/max(0.001, min({L}.MKW, {L}.MKH)+{g}))'),
                 'Angle': Expr(f'-{L}.MKR'), 'MaskWidth': self.w, 'MaskHeight': self.h, 'UseFrameFormatSettings': 0,
                 'SoftEdge': Expr(f'{_n(soft)}*{L}.MKS*{z}/{self.w}') if soft else 0, **self._mb()}
            if border:
                m.update({'Solid': 0, 'BorderWidth': Expr(f'{_n(border)}*{L}.MKS*{z}/{self.w}')})
            return self.tool(f'{L}_{tag}', 'RectangleMask', m, y=-2, size=False)

        def paint(tag, color, m, page=()):
            inp = {**self._fill(color), 'EffectMask': Raw(f'Input {{ SourceOp = {_s(m)}, Source = "Mask", }}')}
            if is_keys(color):
                for k, (a, c) in (('Start', across[:2]), ('End', across[2:])):
                    inp[k] = Expr(f'Point(0.5+({L}.MKX+({_n(a)})*{L}.MKW*{L}.MKS-Stage.CamX)*Stage.CamZ/{self.w}, '
                                  f'0.5-({L}.MKY+({_n(c)})*{L}.MKH*{L}.MKS-Stage.CamY)*Stage.CamZ/{self.h})')
            return self.tool(tag, 'Background', inp, page)

        body = paint(L, fill, mask('shape'), page)
        soft = is_keys(b) or isinstance(b, Expr) or b > 0
        for i, (c, dy, sf, grow) in enumerate(shadow or ()):
            t = paint(f'{L}_shade{i}', c, mask(f'cast{i}', grow, dy, sf))
            self.lay(f'{L}_shade{i}', t, o=Expr(f'{L}.MKO'), b=soft, blur=f'{L}.MKB*Stage.CamZ', life=life)
        self.lay(L, body, b=soft, life=life)
        if line is not None:
            t = paint(f'{L}_line', line, mask('edge', border=line_width))
            self.lay(f'{L}_line', t, o=Expr(f'{L}.MKO'), b=soft, blur=f'{L}.MKB*Stage.CamZ', life=life)
        return L

    def trail(self, name, points, width, color, along=1.0, start=0.0, o=1, x=0, y=0, s=1, pivot=None, across=None, solid=False, life=None):
        """A line through stage points [(x, y), ...], drawn on. `along` = how much of its length is drawn (0..1), number or
        keys; `start` = where the drawn part begins; (x, y) moves the whole line and `s` scales it about `pivot`. `solid` fills the
        shape instead. `rider` puts another layer on its tip."""
        L, z = name, 'Stage.CamZ'
        ox, oy = pivot or (self.w / 2, self.h / 2)
        points = points if solid else even(points)
        pts = ', '.join(f'{{ Linear = true, X = {_n((px - ox) / self.w)}, Y = {_n((oy - py) / self.h)} }}' for px, py in points)
        self.paths[L] = (points, (ox, oy))
        m = {'Center': Expr(f'Point(0.5+({_n(ox)}+{L}.MKX-Stage.CamX)*{z}/{self.w}, 0.5-({_n(oy)}+{L}.MKY-Stage.CamY)*{z}/{self.h})'),
             'Size': Expr(f'{L}.MKS*{z}'), 'MaskWidth': self.w, 'MaskHeight': self.h, 'UseFrameFormatSettings': 0, **self._mb()}
        if not solid:
            m.update({'Solid': 0, 'BorderWidth': Expr(f'{L}.MKW*{L}.MKS*{z}/{self.w}'), 'WriteLength': Expr(f'max(0, {L}.MKA-{L}.MKF)'),
                      'WritePosition': Expr(f'{L}.MKF')})
        m['Polyline'] = Raw(f'Input {{ Value = Polyline {{ {"Closed = true, " if solid else ""}Points = {{ {pts} }} }}, Disabled = true, }}')
        self.tool(f'{L}_shape', 'PolylineMask', m, y=-2, size=False)
        inp = {**self._fill(color), 'EffectMask': Raw(f'Input {{ SourceOp = "{L}_shape", Source = "Mask", }}')}
        if is_keys(color):
            a = across or (points[0][0], points[0][1], points[-1][0], points[-1][1])
            for k, (px, py) in (('Start', a[:2]), ('End', a[2:])):
                inp[k] = Expr(f'Point(0.5+({_n(ox)}+({_n(px - ox)})*MKS+MKX-Stage.CamX)*{z}/{self.w}, '
                              f'0.5-({_n(oy)}+({_n(py - oy)})*MKS+MKY-Stage.CamY)*{z}/{self.h})')
        self.tool(L, 'Background', inp, [('MKA', 'Drawn (0-1)', along), ('MKF', 'From (0-1)', start), ('MKW', 'Width (px)', width), ('MKO', 'Opacity', o),
                                          ('MKX', 'Move X (px)', x), ('MKY', 'Move Y (px)', y), ('MKS', 'Scale', s)])
        return self.lay(L, L, life=life)

    def rider(self, name, path):
        """(x, y) for a layer that sits on the tip of a trail: a motion path driven by the trail's own 'Drawn'."""
        points, (ox, oy) = self.paths[path]
        # a motion path measures its length in parts of the frame; dividing both by the width makes that the length in pixels
        pts = ', '.join(f'{{ Linear = true, X = {_n(px / self.w - .5)}, Y = {_n(.5 - py / self.w)} }}' for px, py in points)
        self._put(f'{name}_Path', 'PolyPath', '\t\t\tDrawMode = "InsertAndModify",\n\t\t\tInputs = {\n'
                  f'\t\t\t\tDisplacement = Input {{ Value = 0, Expression = "{path}.MKA", }},\n'
                  f'\t\t\t\tPolyLine = Input {{ Value = Polyline {{ Points = {{ {pts} }} }}, }}\n\t\t\t}}')
        self.on_path[name] = f'{name}_Path'
        self.rides[name] = path
        return (Expr(f'{_n(ox)}+(MKP.X*{self.w}-{_n(ox)})*{path}.MKS+{path}.MKX'),
                Expr(f'{_n(oy)}+((1-MKP.Y)*{self.w}-{_n(oy)})*{path}.MKS+{path}.MKY'))

    def at(self, tool, control, t):
        """The planned value of a control at `t` seconds, or None when it follows something else."""
        v, ease = self.plan[tool, control]
        return None if isinstance(v, (Expr, Raw)) else value(v, t, ease)

    def tip(self, name, t):
        """Where a rider should be at `t` seconds: the tip of its trail, in stage pixels."""
        path = self.rides[name]
        pts, (ox, oy) = self.paths[path]
        g = [self.at(path, c, t) for c in ('MKA', 'MKS', 'MKX', 'MKY')]
        u = np.linspace(0, 1, len(pts))
        x, y = (float(np.interp(g[0], u, [p[k] for p in pts])) for k in (0, 1))
        return ox + (x - ox) * g[1] + g[2], oy + (y - oy) * g[1] + g[3]

    def outside(self, name, margin=.04, step=2):
        """When layer `name` leaves the frame while it is on: [(from s, to s, pixels missing)]. `margin` = part of the height."""
        a, b = self.spans[name]
        m, runs = margin * self.h, []
        for f in range(max(a, 0), min(b, self.frames - 1) + 1, step):
            t = f / self.fps
            x, y = self.tip(name, t) if name in self.rides else (self.at(name, 'MKX', t), self.at(name, 'MKY', t))
            cx, cy, z = (self.at('Stage', c, t) for c in ('CamX', 'CamY', 'CamZ'))
            half = [(self.at(name, c, t) if (name, c) in self.plan else 0) * self.at(name, 'MKS', t) * z / 2 for c in ('MKW', 'MKH')]
            px, py = self.w / 2 + (x - cx) * z, self.h / 2 + (y - cy) * z
            miss = max(half[0] + m - px, px + half[0] + m - self.w, half[1] + m - py, py + half[1] + m - self.h)
            if miss > 0:
                if runs and f - runs[-1][1] <= step:
                    runs[-1][1:] = [f, max(runs[-1][2], miss)]
                else:
                    runs.append([f, f, miss])
        return [(round(i / self.fps, 2), round(k / self.fps, 2), round(v)) for i, k, v in runs]

    # -------------------------------------------------------------- out
    def text_file(self):
        self.tool('MediaOut1', 'MediaOut', {'Index': '0', 'Input': Raw(f'Input {{ SourceOp = {_s(self.top)}, Source = "Output", }}')}, y=4, size=False)
        n = self.frames - 1
        return ('Composition {\n\tCurrentTime = 0,\n'
                f'\tRenderRange = {{ 0, {n} }},\n\tGlobalRange = {{ 0, {n} }},\n\tHiQ = true,\n'
                f'\tMotionBlur = {"true" if self.blur else "false"},\n'
                '\tTools = ordered() {\n' + ',\n'.join(self.tools) + '\n\t},\n'
                f'\tPrefs = {{ Comp = {{ FrameFormat = {{ Width = {self.w}, Height = {self.h}, Rate = {_n(self.fps)}, }}, }}, }},\n}}\n')

    def save(self, path):
        path = os.path.abspath(path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8', newline='\n') as f:
            f.write(self.text_file())
        return path


TEXT_SIZE = 1.632        # Text+ "Size" for a font of 1 px on a frame 1 px wide. Measured with Geist (capitals .71 em high)
