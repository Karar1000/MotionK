# Making films with MotionK

A film is one file you write. MotionK draws it frame by frame from the time alone, on the graphics card, adds the sound and tells you what came out. Write it any way you like: two routes, both ordinary code, both open all the way down.

| Route | Good for |
|---|---|
| **`scene.html`**: any web page | HTML/CSS/SVG type and layout, GSAP, three.js, WebGL, p5, canvas. Anything a browser can show |
| **`scene.js`**: our film engine | flat layers in real 3D, true motion and focus blur, see-through glass with real light, soap colours, your own shaders |

The usual loop: `motion_study` the reference, `motion_look` closely at the moments that matter, `motion_follow` what has to move just so, write the scene, `film_make` a draft, `motion_look` at your own result as critically as at the reference, `motion_compare`, fix, final. Looking straight at the scene file is the fastest: a sheet of moments for the flow, then the end card and one busy frame alone at full size, where uneven margins and touching letters show. Parts can be made with `first`/`last`, so a change costs seconds. Nothing here decides for you: the numbers are findings, and whoever makes the film may go against every one of them.

Make visuals look better. Don't stop at the first version that works: composition, type size and weight, spacing, colour, light, layering, how each thing arrives and what the camera does while it holds. A film that shows one flat thing at a time looks like slides.

A reference is something to learn from (its pace, its kind of movement, its density, how scenes hand over), not something to trace, unless the person asks for a copy. What they ask for about look and content comes first.

## Route 1: a web page

Put the length in the page: `window.FILM = { w: 1920, h: 1080, fps: 60, dur: 12, bpm: 120, sounds: [...], music: {...} }` (everything but `dur` is optional), or just `window.DURATION = 12`.

Time is ours: `performance.now()`, `Date`, `requestAnimationFrame`, timers, CSS animations, transitions and the Web Animations API all run on a clock that stands still between frames. So write normal code, and every frame comes out exact however slow it is to draw. For a page that wants to be told the time, set `window.__motionkSeek = ms => { ... }`. If it loads things first, set `window.READY = somePromise`; `window.FILM` is read after that, so a page can work out its own `sounds` (the moment each block lands). `window.__motionk` exists only while it is being filmed. Fast frames are drawn several times inside the open shutter and averaged: that is the motion blur (`blur`: 0 none, .5 normal, 1 a lot).

Several hidden windows draw different parts of the film at once, each starting from zero. So use no `Math.random()` without a seed.

GSAP: build one timeline when the page loads and let it play. three.js: `import` it from a CDN or a file beside the page, render inside `requestAnimationFrame`, take the time from its timestamp. A draft (no blur) takes about as long as the film, a final two to four times that: 15 busy seconds in about a minute.

## Route 2: the film engine

```js
const { K, E, on, spring, clamp, mix } = MKFilm;
window.FILM = {
  w: 1920, h: 1080, fps: 60, dur: 6, bpm: 120,
  sounds: [[.5, 'whoosh'], [2, 'pop', .8]], music: { key: 62, chords: [[62,65,69],[58,62,65]], parts: [[0,'intro'],[4,'full']] },
  async load(S) { /* await S.load('photo', 'photo.jpg'): files beside the scene */ },
  draw(t, S) {                                                    // called many times per frame: use only t, keep no state
    S.bg('#ffffff');
    S.cam({ zoom: K(t, [[0, 1], [3, 1.2, 'io']]), ry: K(t, [[0, -8], [6, 8, 'lin']]), ap: 20 });
    S.split('Every frame counts', { size: 150, w: 600, x: 960, y: 540, fill: '#0a0a0a' }, (i, n) => {
      const e = on(t, .4 + i * .06, .7); return { y: 80 * (1 - e), o: e, blur: 14 * (1 - e) }; });
  }
};
```

Units are pixels of the frame at z = 0; x right, y down, z towards the viewer; angles in degrees; every position is the middle of the thing. Later calls lie on top. One moment is drawn at a time, a little later in the shutter, a little aside on the lens and inside the pixel: that average is the motion blur, focus blur and smooth edge.

**Time.** `K(t, [[t0, v0], [t1, v1, ease], ...])` value over time; the ease belongs to the way into that key: a name (`out in io soft lin snap glide`), a cubic-bezier `[a,b,c,d]`, or a number = spring damping 0..1. `on(t, start, seconds, ease = 'out')` 0 to 1. `spring(x, damping, speed)`. `clamp`, `mix(a, b, k)`. A curve that `motion_follow` gives you can be pasted as `[a,b,c,d]`.

**Cuts.** `FILM.cuts = [2, 4.5]` lists the moments where you switch hard from one shot to another (`if (t < 2) a(); else b();`). The shutter closes there, so the two never lie on top of each other in one frame.

**Camera.** `S.cam({ x, y, z, zoom, rx, ry, rz, focus, ap })`: looks at x, y, z; `ap` = how much blurs out of focus (0-60), `focus` = how far in front of the target it is sharp. `S.sharp(() => {...})` = never out of focus. `FILM.lens` (default 1900) smaller = more perspective. `S.cam({})` puts it straight again, for a layer that should not follow.

**Every layer** takes `x y z rx ry rz s sx sy ox oy` (place, turn, size, pivot), `o` opacity, `blur`, `glow` (0..1: adds light), `wipe: { a: angle, at: 0..1, soft }`, `id` (a name: then its box is measured, and `FILM.hero = ['logo', ...]` reports it when the frame cuts it off).

- `S.box({ w, h, r, fill, line, lc, soft, shadow: [[dy, soft, '#0002', grow, dz], ...] })` rounded box, line, soft shape
- `S.text(s, { size, w: weight, font, ls: letter-spacing in em (default -.035; heavy capitals want about -.02), align: 'l'|'c'|'r', fill })` returns its width; `S.measure(s, o)`; `S.split(s, { ...o, by: 'word'|'char' }, (i, n, piece) => ({...}))` pieces with their own movement
- `S.line(points, { w, a, b, fill })` drawn from share a to b of its length; `fill` may be a list of any number of colours along it
- `S.img(key, { w, h, r })` after `S.load(key, url)`; `S.canvas(key, w, h, g => {...})` a drawing made once with canvas commands (returns a picture for `S.img`)
- `S.group(o, () => {...})`, or `S.push(o)` ... `S.pop()`: move things together; `clip: [w, h, r]` cuts them off. `S.fade(o, () => {...})` fades many layers as one picture
- `S.bubble({ w, seed })` a soap bubble
- `S.where()` where the current place lands on screen (x, y, depth)

`fill`: `'#rrggbb'` or `'#rrggbbaa'`, two colours with an angle `['#fff', '#eef', 60]`, or light on a thin film: `{ film: 'metal'|'ink'|'pearl', size, speed }` (ink = dark letters with soap colours for a light ground, pearl = for a dark one).

**Glass** is traced for real: it bends what lies behind it, colours split at the edges, its skin shows soap colours. `S.glass({ shape, p: [4 numbers], q: [4], x, y, z, s: radius in px, rx, ry, rz, t })`:

- `knot` p = [strands, turns, distance from the ring, thickness], q = [flat 0..1, phase, ring .6, melt], good starts `[2,3,.24,.13]` with `[1,0,.6,0]`, `[3,4,.24,.125]` with `[0,0,.6,0]`; `bloom` p = [petals, depth, lean, phase] `[6,.27,.7,0]`, q = `[0,0,.7,0]`; `gyro` p = [fineness, thickness, size, phase] `[4.2,.05,.92,.4]`; `drops` p = [spread, size, melt, seed]; `mark` p = [half width, half thickness, half turns, phase] `[.23,.062,3,.6]`, q = `[.12,0,.68,0]`; `pill` p = [half w, half h, half depth, corner] in units of s; `tube` a spring curve; `ball` p = [radius,0,0,0]
- **your own shape**: `sdf: 'length(p) - .8'`, GLSL that gives the distance from point `p` to the surface (x right, y down, z to the viewer), inside a ball of radius 1 (several lines with `return` work too; `T` is time; `A`, `B` are your `p` and `q`; `smin(a, b, k)` melts, `rot(a)` turns; multiply by .5-.8 if it is bent or twisted). `glsl:` holds helper functions
- `to: 'ball', k: 0..1, p2, q2` turns one shape into another, your own `sdf` too: a knot can roll up into a ball and the ball open into a logo
- `ior` 1.2, `disp` split of colours .065, `film` strength of the skin .3, `tint` .5, `thick` 390 nm, `deep` how far behind it the page lies, `day: 1` for a light ground, `0` for a dark one, `alone: 1` = do not show the page through it, `soap: 1` = only the skin
- A glass logo or letter alone on black: clear glass has nothing to bend there and all but vanishes. `day: 1, alone: 1, tint: 1, film: .7` gives it a body, and a second copy with `day: 0` at half opacity on top gives the depth
- On white, clear glass lives from the dark edges and what it bends: put words or shapes behind it. It is the most costly layer

**Your own everything.**

- `S.shader(glsl, { w, h, u: { speed: 2, tone: [1,.5,.2] }, tex: { photo: 'photo' }, screen: true })` where glsl holds `vec4 paint(vec2 p, vec2 uv)`: p = pixels from the middle, uv = 0..1; `t` and `size` are there, `u` become uniforms, `tex` sampler2Ds. Whole frame by default. Ray marching, noise, particles, fluids, gradients: anything that is a function of time
- `S.live(key, w, h, (g, w, h, t) => {...}, { x, y, hold: true })` a 2D canvas drawn anew every moment (`hold`: once per frame, cheaper)
- `S.put(key, canvas)` any canvas, bitmap or video as a picture for `S.img`: render three.js for time `t` into its own canvas, then `S.img(S.put('scene', renderer.domElement), {})`. `await S.script(url)` in `load` brings a library
- `FILM.post = 'vec3 post(vec3 c, vec2 uv) { ... }'` last pass over the finished frame; `pic(uv)` reads it anywhere, `t` and `view` are there. `FILM.grain`, `FILM.vignette`
- `S.gl` is the WebGL2 context. The engine is `film.js`, `glass.js` and `open.js` beside this guide: read them, or copy and change them

`FILM.samples` raises the least number of moments per frame (default 20) when fine blur or glass looks grainy.

Fonts: every font on the machine by its exact family name (`Geist`; the pixel ones are `Geist Pixel Square`, `Geist Pixel Grid` and so on), others through `@font-face` or `FILM.fonts = ['700 40px "My Font"']`.

## Sound

Either route. Three ways, from quick to free:

1. `sounds: [[time, kind, level?], ...]`: built in are `pop click whoosh bigwhoosh swing slide lift suck fly flip tick thud ripple success boom land logo`; a kind may also be a sound file beside the scene. `music: { key, chords, parts: [[time, part], ...] }` with parts `intro thin groove rise full air hits end`. `bpm` for both. It is one plain house-like score: fine for a draft, not a style to settle for.
2. `scene.sound.py` beside the scene with `def make(film): return samples` (n x 2 at 48 kHz, or `{'music': ..., 'effects': ...}`). `film` holds dur, bpm, sounds. Write any music with numpy. `import motiontrack.film.sound as snd` brings instruments and tools: `snd.Track(dur)` with `.add(time, samples, level)` and `.x`, `kick clap hat stab pad bass bell saws sweep blip thud room wet filt noise env pan loudness limit octaves towards load`, and `snd.make(dur, bpm, sounds, music, balance, loud, kinds={'mine': samples}, bed=music)`: the short way to put your own sounds (by any name you use in `FILM.sounds`) over your own music. `clap pad saws stab sweep room` are stereo (n x 2), the others one channel; `Track.add` and `snd.both` take either.
3. `sound: 'file.wav'` when making the film.

You cannot hear it, but you can see it: every `film_make` and `motion_study` shows the sound as a picture (pitch over time, hits, level, changes in the picture), and `film_make` with `sound_only: true` makes just that in seconds. Compare its octaves with the reference: a mix that is too dark or too thin shows there first.

Put the moment that is seen on the moment that is heard: `motion_study` gives the beat and the hits of a reference, and with `bpm` in your scene the times are `60 / bpm * n`.

## What tends to go wrong

- Everything starts and stops at once. Offset neighbours by 30-80 ms, let one thing leave while the next arrives.
- The picture stands still while people read. Let the camera or the light drift.
- Text cut off by the frame in the middle of a zoom; type too small for a phone; grey text on grey.
- A cut hides nothing: hand over with a shape, a colour, a direction, a word that stays.
- Neighbours of the same colour melt together; a label touches the edge of its box; the end card sits a little off centre.
- `Math.random()`, `Date` or stored state in `draw`: frames then disagree with each other and it flickers.
