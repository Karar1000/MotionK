# MotionK motion spec v1

One file format for every kind of motion MotionK captures, imports, analyses or exports. Every other part of MotionK reads or writes it:

- exporters (Houdini, Blender, USD, glTF, Three.js, GSAP/CSS, Lottie);
- importers;
- analysis and the style library;
- the check loop;
- agents.

Status: **v1.0 draft** (P13). The schema is in [`motiontrack/spec/schema/motionk-1.0.schema.json`](../motiontrack/spec/schema/motionk-1.0.schema.json); the reader, writer and validator are in [`motiontrack/spec/`](../motiontrack/spec/).

## Rules the format is built on

These come from a previous website-motion attempt that failed. It measured too little and mapped everything onto a fixed set of about 9 effects before looking. It never checked its output, so masked wipes became generic fades, and scroll ranges and easings were lost.

1. **Measured samples are the truth and are always kept.** Fitted curves, structure and named patterns are layers on top of the samples, never a replacement for them.
2. **No fixed vocabulary.** Any property can be stored, including shader parameters, CSS variables and custom values. Named patterns are labels with parameters; they never limit what can be stored.
3. **Every simplification states its error.** A fitted curve or tween carries its maximum and RMS error against the samples. A structured form is valid only if it reproduces the samples within the tolerance it states. Otherwise that property keeps its exact curve.
4. **Inputs are recorded, not assumed.** Motion can depend on time, scroll, pointer, hover/click state or a music beat. Each driver's own signal is stored, so scroll-driven motion stays tied to scroll.
5. **Every value says where it came from:** `measured`, `fitted`, `declared` (read from the source's own code or file), `inferred`, `approximate` or `authored`, with a confidence. An agent can tell what it may trust.
6. **Nothing client-specific in the core.** Program details (Houdini pivots, CSS selectors, USD prim paths) live in an entity's `ref` or in namespaced `extensions`.
7. **Readable by an agent, scalable for dense data.** The document is JSON. Large sample arrays may go to binary buffers (as in glTF), so a 4K, 2000-frame dense field doesn't bloat the JSON.

## Layout of a document

```jsonc
{
  "motionk": "1.0",                    // spec version (major.minor); readers accept the same major
  "asset": { ... },                    // generator, source, created, notes
  "clock": { ... },                    // frame rate, start, duration
  "spaces": { ... },                   // coordinate spaces and units
  "drivers": { ... },                  // what motion depends on: time, scroll, pointer, state, beat, ...
  "entities": { ... },                 // things that move: objects, cameras, layers, glyphs, joints, fields
  "channels": [ ... ],                 // one animated property of one entity: samples + curve
  "animations": { ... },               // structure: tweens, staggers, timelines, followers
  "triggers": { ... },                 // when animations start / how they are driven
  "patterns": [ ... ],                 // named patterns found in the motion (labels + parameters)
  "tokens": { ... },                   // motion tokens, W3C Design Tokens 2025.10 compatible
  "quality": { ... },                  // fit / check-loop scores
  "buffers": [ ... ],                  // optional binary sidecars for big arrays
  "extensions": { ... }, "extensionsUsed": [ ... ]
}
```

Only `motionk`, `asset`, `clock` and `entities` are required. A file can be as small as one tween, or a full shot with dense per-frame samples.

## Time: `clock`

- **Times are seconds** (float64) on the document's clock. `t = 0` is `clock.start`'s meaning: capture start, page load, or the shot's first frame.
- **`clock.rate`** is a rational `{ "num": 24000, "den": 1001 }`, so frame numbers convert exactly. `clock.frame_offset` is the source frame number at `t = 0` (138 for beat 3).
- **Sample times are explicit** and need not be regular, which handles dropped frames and variable-rate captures.

## Space and units: `spaces`

Each space has a `kind` and explicit units:

| kind | Convention | Use |
|---|---|---|
| `world3d` | right-handed, **Y up**, `meters_per_unit` (default 1.0), as in glTF and USD | 3D objects, cameras |
| `screen` | CSS px, origin top-left, **+y down**; `width`, `height`, `device_pixel_ratio` | web / app layers (viewport) |
| `page` | like `screen`, but document coordinates (scroll included) | elements that scroll with the page |
| `image` | video pixels, origin top-left, **pixel centres on integers** (OpenCV) | 2D tracks in footage |

- An entity lives in a space, or in its parent entity's local space.
- Sizes are stored too (`entities.*.bounds`), so motion can also be read size-independently. "Moves 40 % of its own height" is what retargeting needs.

**Units** are written on every channel: `m`, `mm`, `px`, `deg`, `rad`, `s`, `1` (unitless) or `%` (of the entity's bounds).

- **3D rotation** is a unit quaternion `[x, y, z, w]` (glTF order), continuous (sign flips removed).
- **2D rotation** is degrees, **unwrapped**: 720 means two full turns, never folded into ±180.

## Inputs: `drivers`

```jsonc
"drivers": {
  "time":        { "kind": "time", "unit": "s" },
  "scroll.page": { "kind": "scroll", "axis": "y", "unit": "px", "element": "html",
                   "signal": { "t": [...], "v": [...] } },        // scroll position over capture time
  "pointer":     { "kind": "pointer", "unit": "px", "space": "screen", "signal": { ... } },
  "hover.card3": { "kind": "state", "values": ["off", "on"], "entity": "card3", "signal": { ... } },
  "beat":        { "kind": "beat", "bpm": 120, "signal": { ... } }
}
```

- **What a driver is.** A channel is a function of one driver, `time` by default. A scroll-scrubbed element is stored against `scroll.page`; recording it against time would be wrong, because its motion depends on how fast the user scrolled.
- **The `signal` field.** It records the driver over capture time, so either view can be rebuilt.

## Things that move: `entities`

```jsonc
"entities": {
  "pose_l": { "kind": "object3d", "space": "world", "name": "left part",
              "pivot": [0.0, 0.12, 0.0],                       // rotation centre, local units
              "bounds": { "min": [...], "max": [...] },
              "ref": { "mesh": "plank_l.obj", "houdini": "/obj/pose_l" } },
  "cam":    { "kind": "camera", "space": "world",
              "lens": { "projection": "perspective", "focal_length_mm": 50, "sensor_mm": [36, 24],
                        "principal_offset_px": [0, 0], "distortion": { "model": "none" } } },
  // footage cameras may give pixel intrinsics instead (exact for solver output):
  // "lens": { "projection": "perspective", "image_px": [1920, 1080], "fx": 2860.4, "fy": 2860.4, "cx": 959.5, "cy": 539.5 }
  "card3":  { "kind": "layer2d", "space": "page", "parent": "grid",
              "pivot": ["50%", "50%"],                         // CSS transform-origin
              "bounds": { "x": 120, "y": 880, "w": 320, "h": 420 },
              "ref": { "selector": "#work .card:nth-child(3)" } }
}
```

**`kind`:**

| kind | What it is |
|---|---|
| `group` | container |
| `object3d` | rigid or deformable 3D object |
| `camera` | camera |
| `light` | light |
| `layer2d` | element, layer or sprite |
| `text` | text block |
| `glyph` | one character, word or line of split text |
| `joint` | skeleton joint |
| `deformer` | lattice, blend shapes |
| `field` | dense motion field: optical flow / velocity, for simulation guides |
| `material` | shader or material whose parameters animate |

- **Camera orientation:** a camera looks down its local **−Z** with **+Y up**, as in glTF and USD. Solver cameras (OpenCV: +Z forward, +Y down) are converted on the way in.
- **Hierarchy:** `parent` builds the hierarchy, so channels are local to the parent.
- **`ref`:** says how to find the thing in the source or a target. It is free-form and namespaced by program.
- **Fields:** a `field` entity is a regular grid over the picture, described by `grid`: `size` (columns, rows), `origin_px` (centre of the first cell), `step_px` and `image_px`. Its channels are `array`s, stored frame by frame, row by row from the top left:

| Channel | Meaning |
|---|---|
| `velocity` | 2 numbers per cell in `px/s` (x right, y down) in an `image` space; 3 in `m/s` in a `world3d` space |
| `position` | world fields only: where each cell is, in `m`; missing where it is off the plane |
| `confidence` | 0–1 |
| `side` | where the velocity was measured: 0 around the frame, 1 after it, −1 before it |

  `motiontrack.flow` writes and reads them.

## Animated values: `channels`

One channel = one property of one entity, driven by one driver.

```jsonc
{
  "id": "card3.ty", "target": "card3", "property": "translation.y", "type": "scalar", "unit": "px",
  "driver": "time",
  "samples": { "t": [0.000, 0.0167, ...], "v": [40.0, 39.1, ...],
               "sigma": [0.1, ...],                 // optional 1-sigma uncertainty per sample
               "flags": [0, 0, 2, ...] },           // optional: 1 = occluded, 2 = interpolated over a gap
  "curve": { "keys": [ { "t": 0.40, "v": 40, "interp": "bezier", "out": [0.12, 0.0] },
                       { "t": 1.00, "v": 0,  "in": [-0.18, 0.0] } ] },
  "fit": { "max_err": 0.21, "rms_err": 0.07, "tol": 0.25 },
  "provenance": { "origin": "measured", "method": "frozen-clock browser capture", "confidence": 1.0 },
  "from_animation": "reveal.card3"                  // if this channel is generated by a structure item
}
```

**`property`.** Canonical names, with dots for components:

| Group | Properties |
|---|---|
| Transform | `translation` (vec3 / vec2), `rotation` (quat in 3D; degrees in 2D), `scale`, `skew`, `matrix` (mat3 / mat4, for perspective and homographies that don't decompose) |
| Appearance | `opacity`, `color` (with `colorspace`), `blur`, `brightness`, `clip.inset`, `clip.radius`, `mask.progress` |
| Camera | `focal_length`, `focus_distance`, `aperture` |
| Deformation | `weights` (blend shapes), `lattice` |
| Anything else | `param.<name>`: shader uniforms, CSS variables, custom values. The open namespace is what keeps the format from becoming a fixed vocabulary |

**`type`:** `scalar`, `vec2`, `vec3`, `vec4`, `quat`, `color`, `mat3`, `mat4`, `bool`, `enum`, `array`.

**`samples`** are the measured truth (rule 1):
- For non-scalar types, `v` is a flat row-major list, or a buffer reference: `{ "buffer": 0, "offset": 0, "count": 79, "dtype": "f4" }`.
- Every buffer is little-endian.

**`curve`** is the editable, fitted form. Keys are `{ t, v, interp, in, out }`, where `interp` is how the segment *after* the key interpolates:

| `interp` | Meaning |
|---|---|
| `constant` | holds the value |
| `linear` | straight line |
| `bezier` | `out` / `in` handles are `[dt, dv]` offsets in time × value space, as in Blender, After Effects, Houdini and USD splines. A CSS `cubic-bezier()` is the special case with normalised handles. glTF's `CUBICSPLINE` (Hermite) converts exactly (handle = tangent × segment length / 3) |
| `slerp` | quaternion keys |
| `easing` | the segment follows an `easing` object (below) from this key's value to the next |
| `spring` | a physical spring from this key to the next: `stiffness`, `damping`, `mass`, `velocity` |
| `noise` | **reserved** for procedural noise (camera shake, P21): not evaluable in v1.0, so a v1.0 file that uses it must also keep `samples` |

**SE(3) splines (reserved).** `curve.kind: "se3_bspline"` is reserved for storing the solver's native continuous-time pose spline. It is defined when the solver exports it. Until then, 3D poses are `translation` (vec3) + `rotation` (quat) channels with dense samples.

**`fit`** must be present whenever a `curve` sits next to `samples` (rule 3).

## Easings

These appear inside curves, animations and tokens:

```jsonc
{ "type": "cubic-bezier", "p": [0.16, 1, 0.3, 1] }
{ "type": "spring", "stiffness": 170, "damping": 26, "mass": 1, "velocity": 0 }    // physical units
{ "type": "spring", "duration": 0.6, "bounce": 0.15 }                             // perceptual form
{ "type": "steps", "n": 4, "position": "jump-end" }
{ "type": "points", "points": [[0, 0], [0.1, 0.33], ..., [1, 1]] }                // CSS linear()
{ "type": "named", "family": "gsap", "name": "power3.out", "approx": { "type": "cubic-bezier", ... } }
```

Spring maths, so every reader plays the same curve. A spring starts at rest offset 1 from its target and its
progress is `1 - x(t)`, with `x(0) = 1`, `x'(0) = -velocity`, `omega0 = sqrt(stiffness / mass)` and
`zeta = damping / (2 sqrt(stiffness * mass))`:

- under-damped (`zeta < 1`): `x = e^(-zeta omega0 t) (cos(wd t) + ((zeta omega0 - velocity) / wd) sin(wd t))`, `wd = omega0 sqrt(1 - zeta^2)`
- critical (`zeta = 1`): `x = e^(-omega0 t) (1 + (omega0 - velocity) t)`
- over-damped (`zeta > 1`): the sum of two decaying exponentials with the same start conditions

The perceptual form is defined as `mass = 1`, `omega0 = 2 pi / duration`, `zeta = 1 - bounce` for `bounce >= 0`
and `zeta = 1 / (1 + bounce)` for `bounce < 0`. In a key curve a spring segment ends at the next key's time; the
writer picks that time where the spring has settled within the channel's `fit.tol`.

A `named` easing always carries an `approx` that any program can play. The name is extra information, not a requirement.

## Structure: `animations` and `triggers`

This layer holds what a person would write: tweens, staggers, timelines, and motion that follows an input.

```jsonc
"animations": {
  "reveal.card3": { "type": "tween", "target": "card3",
                    "props": { "translation.y": { "from": 40, "to": 0 }, "opacity": { "from": 0, "to": 1 } },
                    "delay": 0.40, "duration": 0.60, "easing": "{easing.out-expo}",   // token reference
                    "trigger": "enter.grid", "fit": { "max_err": 0.21, "tol": 0.25, "unit": "px" } },
  "reveal.cards": { "type": "stagger", "targets": ["card1", "card2", "card3"], "each": 0.08,
                    "from": "start", "base": "reveal.card3" },
  "intro":        { "type": "timeline", "children": [ { "ref": "hero.title", "at": 0 },
                                                      { "ref": "reveal.cards", "at": 0.3 } ] },
  "cursor.dot":   { "type": "follow", "target": "dot", "input": "pointer",
                    "model": { "type": "spring", "stiffness": 300, "damping": 30, "mass": 1 } },
  "hero.scrub":   { "type": "map", "target": "hero", "input": "scroll.page",
                    "range_in": [0, 900], "property": "translation.y", "range_out": [0, -300],
                    "easing": { "type": "points", "points": [...] }, "clamp": true }
},
"triggers": {
  "enter.grid": { "on": "enter-viewport", "entity": "grid", "threshold": "top 80%", "once": true },
  "load":       { "on": "load" },
  "pin.hero":   { "on": "scroll-range", "driver": "scroll.page", "start": 0, "end": 900,
                  "mode": "scrub", "pin": "hero", "lag": 0.1 }
}
```

- **Types.** `type` is one of `tween`, `stagger`, `timeline`, `follow`, `map`, `loop` or `state`. `state` covers hover/press in-and-out pairs.
- **Trigger `on` values:**
  - `load`, `time`;
  - `enter-viewport`, `leave-viewport`;
  - `scroll-range`;
  - `hover`, `press`, `click`, `focus`;
  - `beat`, `event`.
- **Trigger `mode` values:** `play`, `scrub`, `toggle`, `pin`.
- **Fit error.** Every structure item states its `fit` against the samples of the channels it generates. Channels point back to it with `from_animation`.

## Named patterns: `patterns`

```jsonc
[ { "name": "fade-up-reveal", "members": ["reveal.cards"], "confidence": 0.93,
    "params": { "distance": { "v": 40, "unit": "px" }, "duration": 0.6, "stagger": 0.08 } } ]
```

Labels for analysis and search (P17), with parameters. They are always derived from the layers below, never the only record.

## Motion tokens: `tokens`

These follow the W3C **Design Tokens Format Module 2025.10**, so design-token tools read them directly:
- `duration`: `{ "value": 200, "unit": "ms" }`;
- `cubicBezier`: `[x1, y1, x2, y2]`;
- the `transition` composite: `duration`, `delay`, `timingFunction`.

MotionK-only types (springs, staggers, distances) go under `$extensions.motionk`:

```jsonc
"tokens": {
  "duration": { "fast": { "$type": "duration", "$value": { "value": 200, "unit": "ms" } } },
  "easing":   { "out-expo": { "$type": "cubicBezier", "$value": [0.16, 1, 0.3, 1] } },
  "stagger":  { "grid": { "$type": "duration", "$value": { "value": 80, "unit": "ms" },
                          "$extensions": { "motionk": { "role": "stagger" } } } }
}
```

Animations reference tokens with the Design Tokens alias syntax, `"{easing.out-expo}"`.

## Provenance: `provenance`

`provenance` can appear on any channel, animation, pattern or token:

| Field | Values |
|---|---|
| `origin` | `measured`, `fitted`, `declared`, `inferred`, `approximate`, `authored` |
| `method` | free text, e.g. "model-based solve: point tracks + outlines + creases" |
| `confidence` | 0–1 |
| `source` | optional pointer to where it came from (a source file and line, a CSS rule) |

## Quality: `quality`

Per entity and for the whole document. It holds fit scores and check-loop scores; for example:
- per-frame IoU and reprojection error (3D);
- per-element px / opacity / timing error after re-rendering (web).

These are the numbers that say how far to trust the file.

## Extensions

As in glTF:
- `extensions` holds namespaced objects, e.g. `extensions.motionk_houdini.build_transform` for the exact Houdini transform order and pivots;
- `extensionsUsed` lists them;
- `extensionsRequired` lists the ones a reader must understand.

Readers ignore unknown fields and unknown extensions that are not required.

## Versioning

- **`motionk` is `"major.minor"`.**
- **Minor versions** only add optional fields.
- **Major versions** can change meaning.
- **Readers** accept any minor version of their own major version.

## Mapping to other formats

| Format | How the spec maps |
|---|---|
| USD | `world3d` = USD stage with `upAxis Y`, `metersPerUnit`. `samples` → time samples; `curve` bezier keys → USD splines (v25.08+), else baked samples. Quaternion rotation → `xformOp:orient`. Camera lens values are written in tenths of a scene unit, as USD defines them. **Import** gives every prim its world pose (parents applied, all transform ops evaluated) in metres, Y up; a prim keeps its own axes, and `ref` holds its path and the file's `meters_per_unit`. A pose sheared by its parents has no exact translation/rotation/scale and becomes a `matrix` channel (`mat4`, row-major, column vectors: translation in the last column). |
| glTF 2.0 | `samples` / `linear` / `slerp` keys → `LINEAR` samplers; `bezier` → `CUBICSPLINE` (exact for Hermite-compatible handles); `constant` → `STEP`. Cameras → glTF perspective cameras. |
| Houdini / Blender | Bezier keys → keyframes with handles; quaternions → Euler with chosen order, unwrapped. Pivots and transform order go in `extensions`. |
| GSAP / CSS / WAAPI | `tween` / `stagger` / `timeline` → `gsap.timeline()` or `@keyframes`; `map` + `scroll-range` → ScrollTrigger or CSS scroll-driven animations; `spring` → CSS `linear()` points or a spring in code. |
| Lottie 1.0 | `layer2d` → layers; bezier keys → Lottie keyframes (normalised in/out tangents); `screen` space px. |
| W3C Design Tokens 2025.10 | `tokens` is a valid token document as-is. |

## Acceptance (P13 is done when)

1. The JSON Schema validates every example in `tests/assets/spec/` and rejects a set of broken ones.
2. **3D round trip.** Solver output → spec → Houdini keys gives the same keys as today's exporter, within 1e-9.
3. **Web round trip.** A capture bundle → spec → GSAP, re-rendered, scores as well as P7's direct path on the test fixtures.
4. **Curves and samples agree.** Evaluating every `curve` at its `samples.t` reproduces `samples.v` within the stated `fit.max_err`.
