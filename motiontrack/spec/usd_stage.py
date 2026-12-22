"""Read the transforms and cameras of a USD stage, with or without Pixar's `usd-core`.

`open_stage` returns a `Stage` holding the layer settings and a flat, parents-first list of `Prim`. Two backends
fill it in:

  - `pxr`: Pixar's own library. Reads `.usda`, `.usdc`, `.usdz` and everything USD can compose (references,
    payloads, variants, instances, splines). Used whenever `usd-core` is installed.
  - `text`: a parser for a single self-contained `.usda` file, with no dependencies beyond numpy. It evaluates
    every transform op in the USD schema and raises `UsdReadError` on anything it cannot read, so an unsupported
    file never turns into wrong motion.

Matrices are 4x4 float64 in USD's row-vector convention (`p * M`, translation in the last row).
"""
import math
import os
import re
import warnings

import numpy as np

GEOMETRY = {'Mesh', 'Cube', 'Sphere', 'Cylinder', 'Cylinder_1', 'Capsule', 'Capsule_1', 'Cone', 'Plane', 'Points',
            'PointInstancer', 'BasisCurves', 'NurbsCurves', 'HermiteCurves', 'NurbsPatch', 'TetMesh', 'Volume'}
LIGHTS = {'DistantLight', 'DiskLight', 'RectLight', 'SphereLight', 'CylinderLight', 'GeometryLight', 'DomeLight',
          'DomeLight_1', 'PortalLight'}
XFORMABLE = {'Xform', 'Camera', 'SkelRoot', 'Skeleton'} | GEOMETRY | LIGHTS
CAMERA_ATTRS = ('focalLength', 'horizontalAperture', 'verticalAperture', 'horizontalApertureOffset',
                'verticalApertureOffset', 'clippingRange', 'projection')
_INSTALL = 'install usd-core (pip install usd-core) to read this file'


class UsdReadError(ValueError):
    """The file holds something this reader cannot turn into correct motion."""


class Stage:
    def __init__(self, backend, prims, up_axis, meters_per_unit, time_codes_per_second, fps, start, end):
        self.backend = backend
        self.prims = prims
        self.up_axis = up_axis
        self.meters_per_unit = meters_per_unit
        self.time_codes_per_second = time_codes_per_second
        self.fps = fps
        self.start, self.end = start, end            # time codes


class Prim:
    """`times`: time codes where the local transform has samples. `local(tc)`: local-to-parent matrix.
    `attrs`: camera attribute name -> `(times, value_at(tc))`."""

    def __init__(self, path, type_name, parent, times=(), local=None, has_ops=False, resets=False, attrs=None):
        self.path, self.type, self.parent = path, type_name, parent
        self.name = path.rsplit('/', 1)[-1]
        self.times = sorted(set(float(t) for t in times))
        self.local = local or (lambda tc: np.eye(4))
        self.has_ops, self.resets = has_ops, resets
        self.attrs = attrs or {}

    def chain(self):
        """This prim and the ancestors whose transforms apply to it, nearest first."""
        p = self
        while p is not None:
            yield p
            p = None if p.resets else p.parent

    def world(self, tc):
        M = np.eye(4)
        for p in self.chain():
            M = M @ p.local(tc)
        return M

    def world_times(self):
        return sorted(set(t for p in self.chain() for t in p.times))


def open_stage(path_or_text, backend=None):
    """Open a USD file, or the text of a `.usda` layer. `backend`: 'pxr', 'text' or None (pxr if installed)."""
    s = str(path_or_text)
    is_text = s.lstrip('\ufeff').startswith('#usda')
    if not is_text and not os.path.isfile(s):
        raise FileNotFoundError(f'no such USD file: {s[:200]}')
    if backend not in (None, 'pxr', 'text'):
        raise ValueError(f"backend must be 'pxr', 'text' or None, not {backend!r}")
    if backend is None:
        try:
            import pxr  # noqa: F401
            backend = 'pxr'
        except ImportError:
            backend = 'text'
    if backend == 'pxr':
        return _open_pxr(s, is_text)
    if not is_text:
        with open(s, 'rb') as fh:
            raw = fh.read()
        if not raw.lstrip(b'\xef\xbb\xbf').startswith(b'#usda'):
            raise UsdReadError(f'{os.path.basename(s)} is not USD ASCII; {_INSTALL}')
        s = raw.decode('utf-8-sig')
    return _open_text(s)


# ---------------------------------------------------------------------- pxr backend
def _check_clips(prim, path):
    """Value clips keep a prim's motion in other files. USD plays a prim whose clip file is missing as standing still."""
    from pxr import Usd
    if not prim.HasAuthoredMetadata('clips'):
        return
    api = Usd.ClipsAPI(prim)
    for name in api.GetClips():
        for asset in api.ComputeClipAssetPaths(name):
            if not asset.resolvedPath:
                raise UsdReadError(f'{path} takes its motion from the clip file {asset.path}, which cannot be found')


def _open_pxr(src, is_text):
    from pxr import Sdf, Tf, Usd, UsdGeom

    try:
        if is_text:
            layer = Sdf.Layer.CreateAnonymous('.usda')
            layer.ImportFromString(src)
            stage = Usd.Stage.Open(layer)
        else:
            stage = Usd.Stage.Open(os.path.abspath(src))
    except Tf.ErrorException as e:
        raise UsdReadError(f'usd-core could not read this file: {e}') from e
    errors = stage.GetCompositionErrors()
    if errors:
        warnings.warn(f'USD stage has {len(errors)} composition error(s), parts of it may be missing: {errors[0]}')

    def animated(attr):
        """Time codes where the attribute has samples or spline knots."""
        times = list(attr.GetTimeSamples())
        if hasattr(attr, 'HasSpline') and attr.HasSpline():
            times += [float(t) for t in attr.GetSpline().GetKnots().keys()]
        return times

    prims, by_path = [], {}
    for p in Usd.PrimRange.Stage(stage, Usd.TraverseInstanceProxies()):
        path = str(p.GetPath())
        parent = by_path.get(str(p.GetPath().GetParentPath()))
        out = Prim(path, str(p.GetTypeName()), parent)
        xf = UsdGeom.Xformable(p)
        if xf:
            ops = xf.GetOrderedXformOps()
            out.has_ops, out.resets = bool(ops), xf.GetResetXformStack()
            out.times = sorted(set(float(t) for op in ops for t in animated(op.GetAttr())))
            # `keep` holds the stage: its prims expire as soon as nothing refers to it
            out.local = lambda tc, xf=xf, keep=stage: np.array(xf.GetLocalTransformation(Usd.TimeCode(tc)), np.float64)
        if p.IsA(UsdGeom.Camera):
            for name in CAMERA_ATTRS:
                a = p.GetAttribute(name)
                if a and a.HasAuthoredValue():
                    out.attrs[name] = (sorted(animated(a)), lambda tc, a=a, keep=stage: a.Get(Usd.TimeCode(tc)))
        _check_clips(p, path)
        prims.append(out)
        by_path[path] = out
    return Stage('pxr', prims, str(UsdGeom.GetStageUpAxis(stage)), float(UsdGeom.GetStageMetersPerUnit(stage)),
                 float(stage.GetTimeCodesPerSecond()), float(stage.GetFramesPerSecond()) if
                 stage.HasAuthoredMetadata('framesPerSecond') else float(stage.GetTimeCodesPerSecond()),
                 float(stage.GetStartTimeCode()), float(stage.GetEndTimeCode()))


# ---------------------------------------------------------------------- text backend: grammar
_SPACE = re.compile(r'(?:[\s;,]+|#[^\n]*)*')
_STRING = r'"""(?:[^\\]|\\.)*?"""|\'\'\'(?:[^\\]|\\.)*?\'\'\'|"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\''
_ASSET = r'@@@.*?@@@|@[^@\n]*@'
_LITERAL = re.compile(f'{_STRING}|{_ASSET}|<[^>\n]*>|[^\\s;,(){{}}\\[\\]=]+', re.DOTALL)
_STR_RE = re.compile(_STRING, re.DOTALL)
_PRIM = re.compile(r'(def|over|class)\b\s*([A-Za-z_][\w:]*)?\s*("(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\')')
_HEADER = re.compile(r'[^\n;=(){}"\'@#]+')
_CLOSE = {'(': ')', '[': ']', '{': '}'}
# Inside a bracket only the same bracket kind, strings, assets and comments matter; this skips big arrays quickly.
_SCAN = {o: re.compile(f'{_STRING}|{_ASSET}|#[^\n]*|[{re.escape(o + c)}]', re.DOTALL) for o, c in _CLOSE.items()}
_NUM = r'[-+]?(?:inf|nan|(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)'
_NUM_RE = re.compile(_NUM)
_SAMPLE = re.compile(rf'({_NUM})\s*:\s*(None\b|\((?:[^()]|\([^()]*\))*\)|{_STRING}|{_NUM})\s*(?:,|$)')
_ARCS = {'references', 'payload', 'payloads', 'inherits', 'specializes', 'variantSets', 'subLayers', 'clips'}


def _line(text, pos):
    return text.count('\n', 0, pos) + 1


def _space(text, pos):
    return _SPACE.match(text, pos).end()


def _skip_bracket(text, pos):
    """`pos` is at an opening bracket; return the position after its closing one."""
    scan, opener, depth, i = _SCAN[text[pos]], text[pos], 0, pos
    while True:
        m = scan.search(text, i)
        if not m:
            raise UsdReadError(f'line {_line(text, pos)}: "{opener}" is never closed')
        i = m.end()
        if m.group() == opener:
            depth += 1
        elif m.group() == _CLOSE[opener]:
            depth -= 1
            if depth == 0:
                return i


def _skip_value(text, pos):
    if pos < len(text) and text[pos] in _CLOSE:
        return _skip_bracket(text, pos)
    m = _LITERAL.match(text, pos)
    if not m:
        raise UsdReadError(f'line {_line(text, pos)}: expected a value')
    return m.end()


def _next(text, pos, closer=None):
    """Read one statement. Returns `(statement, position after it)`:

      ('prim', specifier, type, name, metadata)   position = start of the prim's body, after its "{"
      ('set', header, value)                      `value` is raw text, or None for a bare declaration
      None                                        `closer` (or the end of the text) was reached
    """
    pos = _space(text, pos)
    if pos >= len(text):
        if closer:
            raise UsdReadError(f'the file ends before a "{closer}"')
        return None, pos
    if text[pos] == closer:
        return None, pos + 1
    m = _PRIM.match(text, pos)
    if m:
        pos, meta = _space(text, m.end()), ''
        if text[pos:pos + 1] == '(':
            end = _skip_bracket(text, pos)
            meta, pos = text[pos + 1:end - 1], _space(text, end)
        if text[pos:pos + 1] != '{':
            raise UsdReadError(f'line {_line(text, pos)}: prim {m.group(3)} has no body')
        return ('prim', m.group(1), m.group(2) or '', m.group(3)[1:-1], meta), pos + 1
    m = _STR_RE.match(text, pos)                                 # a bare documentation string in metadata
    if m:
        return ('set', 'doc', None), m.end()
    m = _HEADER.match(text, pos)
    if not m:
        raise UsdReadError(f'line {_line(text, pos)}: cannot read {text[pos:pos + 40]!r}')
    header, pos, value = m.group().strip(), m.end(), None
    if header == 'variantSet':                                   # variantSet "name" = { "option" { ... } }
        pos = _space(text, _skip_value(text, pos))
    if text[pos:pos + 1] == '=':
        pos = _space(text, pos + 1)
        end = _skip_value(text, pos)
        value, pos = text[pos:end], end
    after = _space(text, pos)
    if text[after:after + 1] == '(':                             # the property's own metadata
        pos = _skip_bracket(text, after)
    return ('set', header, value), pos


def _settings(text):
    """Top-level `key = value` pairs of a metadata block. List-edit words (`prepend` ...) are dropped."""
    out, pos = {}, 0
    while True:
        st, pos = _next(text, pos)
        if st is None:
            return out
        if st[0] == 'set' and st[2] is not None:
            out[st[1].split()[-1]] = st[2]


def _check_arcs(meta, where):
    for key in _ARCS & set(meta):
        if meta[key].strip() not in ('None', '[]', '{}'):
            raise UsdReadError(f'{where} uses {key}, which the built-in text reader cannot follow; {_INSTALL}')


# ---------------------------------------------------------------------- text backend: values and transform ops
def _numbers(value):
    return np.array([float(x) for x in _NUM_RE.findall(value)], np.float64)


def _parse(value, where):
    """One value: tuple/matrix/number -> array, string -> str."""
    if value == 'None':
        raise UsdReadError(f'{where} has a blocked value (None)')
    if value[0] in '"\'':
        return value.strip('"\'')
    v = _numbers(value)
    if not len(v):
        raise UsdReadError(f'{where}: cannot read value {value[:40]!r}')
    return v


def _slerp(a, b, u):
    d = float(a @ b)
    if d < 0:
        b, d = -b, -d
    if d > 1 - 1e-9:
        q = a + u * (b - a)
    else:
        th = math.acos(min(d, 1.0))
        q = (math.sin((1 - u) * th) * a + math.sin(u * th) * b) / math.sin(th)
    return q


class _Attr:
    """A default value and time samples, interpolated the way USD does it (linear, slerp for quaternions)."""

    def __init__(self, where):
        self.where, self.type, self.default, self.t, self.v = where, '', None, [], []

    def set(self, field, value):
        if field == '':
            self.default = None if value is None else _parse(value, self.where)
        elif field == 'timeSamples':
            body = re.sub(r'#[^\n]*', '', value[1:-1]).strip()
            pairs, pos = [], 0
            while pos < len(body):
                m = _SAMPLE.match(body, pos)
                if not m:
                    raise UsdReadError(f'{self.where}: cannot read time samples near {body[pos:pos + 40]!r}')
                pairs.append((float(m.group(1)), _parse(m.group(2), self.where)))
                pos = m.end()
                while pos < len(body) and body[pos].isspace():
                    pos += 1
            pairs.sort(key=lambda p: p[0])
            self.t, self.v = [p[0] for p in pairs], [p[1] for p in pairs]
        else:
            raise UsdReadError(f'{self.where}.{field} is not something the built-in text reader can evaluate; {_INSTALL}')

    def at(self, tc):
        if not self.t:
            return self.default
        i = int(np.searchsorted(self.t, tc, side='right')) - 1
        if i < 0:
            return self.v[0]
        if i == len(self.t) - 1 or self.t[i] == tc or isinstance(self.v[i], str):
            return self.v[i]
        u = (tc - self.t[i]) / (self.t[i + 1] - self.t[i])
        if self.type.startswith('quat'):
            return _slerp(self.v[i], self.v[i + 1], u)
        return self.v[i] + u * (self.v[i + 1] - self.v[i])


def _axis_rotation(axis, deg):
    """Row-vector 4x4 rotation about X, Y or Z."""
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    i, j = {'X': (1, 2), 'Y': (2, 0), 'Z': (0, 1)}[axis]
    M = np.eye(4)
    M[i, i] = M[j, j] = c
    M[i, j], M[j, i] = s, -s
    return M


def _op_matrix(kind, v, where):
    M = np.eye(4)
    if v is None:                                                # declared without a value: USD treats it as identity
        return M
    need = {'orient': 4, 'transform': 16}.get(kind, 1 if re.fullmatch(r'(translate|scale|rotate)[XYZ]', kind) else 3)
    if len(v) != need:
        raise UsdReadError(f'{where}: expected {need} numbers, found {len(v)}')
    if kind == 'translate':
        M[3, :3] = v
    elif kind == 'scale':
        M[0, 0], M[1, 1], M[2, 2] = v
    elif re.fullmatch(r'translate[XYZ]', kind):
        M[3, 'XYZ'.index(kind[-1])] = v[0]
    elif re.fullmatch(r'scale[XYZ]', kind):
        i = 'XYZ'.index(kind[-1])
        M[i, i] = v[0]
    elif re.fullmatch(r'rotate[XYZ]', kind):
        M = _axis_rotation(kind[-1], v[0])
    elif kind in ('rotateXYZ', 'rotateXZY', 'rotateYXZ', 'rotateYZX', 'rotateZXY', 'rotateZYX'):
        for ax in kind[-3:]:                                     # rotateXYZ turns about X first, then Y, then Z
            M = M @ _axis_rotation(ax, v['XYZ'.index(ax)])
    elif kind == 'orient':
        n = np.linalg.norm(v)
        w, x, y, z = v / n if n > 1e-12 else (1.0, 0.0, 0.0, 0.0)
        M[:3, :3] = [[1 - 2 * (y * y + z * z), 2 * (x * y + z * w), 2 * (x * z - y * w)],
                     [2 * (x * y - z * w), 1 - 2 * (x * x + z * z), 2 * (y * z + x * w)],
                     [2 * (x * z + y * w), 2 * (y * z - x * w), 1 - 2 * (x * x + y * y)]]
    elif kind == 'transform':
        M = v.reshape(4, 4)
    else:
        raise UsdReadError(f'{where}: unknown transform op')
    return M


def _transform(prim, ops, order):
    """Fill in `prim`'s transform from its ops and the raw `xformOpOrder` value."""
    if order is None or order == 'None':
        if ops:
            warnings.warn(f'{prim.path} has transform ops but no xformOpOrder; USD ignores them, so MotionK does too')
        return
    stack = []
    for token in (s[1:-1] for s in _STR_RE.findall(order)):
        if token == '!resetXformStack!':
            stack, prim.resets = [], True
            continue
        inverse = token.startswith('!invert!')
        name = token[8:] if inverse else token
        if not name.startswith('xformOp:') or name not in ops:
            raise UsdReadError(f'{prim.path}: xformOpOrder lists {token!r}, which the prim does not define')
        where = f'{prim.path}.{name}'
        kind = name.split(':')[1]
        _op_matrix(kind, ops[name].at(0.0), where)               # fail now on an op we cannot evaluate
        stack.append((kind, inverse, ops[name], where))

    def local(tc):
        M = np.eye(4)
        for kind, inverse, attr, where in reversed(stack):       # the first op listed is the outermost
            A = _op_matrix(kind, attr.at(tc), where)
            M = M @ (np.linalg.inv(A) if inverse else A)
        return M

    prim.local, prim.has_ops = local, bool(stack)
    prim.times = sorted(set(t for _, _, a, _ in stack for t in a.t))


def _read_prims(text, pos, parent, prims, closer=None):
    """Read statements up to `closer`, appending every prim to `prims`. Returns (properties of `parent`, end)."""
    props = []
    while True:
        st, pos = _next(text, pos, closer)
        if st is None:
            return props, pos
        if st[0] == 'set':
            props.append(st[1:])
            continue
        _, spec, type_name, name, meta = st
        path, meta = f'{parent.path if parent else ""}/{name}', _settings(meta)
        if spec != 'def' or meta.get('active') in ('false', '0'):         # not part of the composed scene
            pos = _skip_bracket(text, pos - 1)
            continue
        _check_arcs(meta, path)
        prim = Prim(path, type_name, parent)
        prims.append(prim)
        body, pos = _read_prims(text, pos, prim, prims, '}')
        _set_properties(prim, body)


def _set_properties(prim, props):
    ops, cam, order = {}, {}, None
    for header, value in props:
        words = header.split()
        if words[0] == 'variantSet':
            raise UsdReadError(f'{prim.path} uses variants, which the built-in text reader cannot follow; {_INSTALL}')
        if len(words) < 2:
            continue
        name, _, field = words[-1].partition('.')
        if name == 'xformOpOrder':
            order = value
        elif name.startswith('xformOp:') or (prim.type == 'Camera' and name in CAMERA_ATTRS):
            a = (ops if name.startswith('xformOp:') else cam).setdefault(name, _Attr(f'{prim.path}.{name}'))
            a.type = words[-2]
            a.set(field, value)
    if ops and prim.type not in XFORMABLE:
        raise UsdReadError(f'{prim.path}: transform ops on a prim of type {prim.type or "(none)"}; {_INSTALL}')
    _transform(prim, ops, order)
    prim.attrs = {k: (a.t, a.at) for k, a in cam.items() if a.t or a.default is not None}


def _open_text(text):
    text = text.lstrip('\ufeff')
    pos, meta = _space(text, 0), {}                              # `#usda 1.0` reads as a comment
    if text[pos:pos + 1] == '(':
        end = _skip_bracket(text, pos)
        meta, pos = _settings(text[pos + 1:end - 1]), end
    _check_arcs(meta, 'the layer')
    prims = []
    _read_prims(text, pos, None, prims)

    def num(key, default):
        return float(_numbers(meta[key])[0]) if key in meta else default

    # Defaults are USD's own: Y up, centimetres, 24 time codes per second
    fps = num('framesPerSecond', None)
    tcps = num('timeCodesPerSecond', fps or 24.0)
    return Stage('text', prims, meta.get('upAxis', '"Y"').strip('"\''), num('metersPerUnit', 0.01), tcps,
                 fps or tcps, num('startTimeCode', 0.0), num('endTimeCode', 0.0))
