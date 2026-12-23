# Capture bundle v1: what a website recording must contain

This is the agreement between the **recorder** (plan item P6), which drives a site and records it, and the **analyser** (P7), which measures the motion and writes GSAP/CSS code. Any recorder that writes this format works with the analyser.

The analyser does its own exact measurement from the pixels. It needs pixels it can trust, a clock it can trust, and inputs it can replay. Everything else is a hint.

## Layout

```
my_capture/
  manifest.json      required: what, how, when
  frames/            required: 000000.png, 000001.png, ... (or frames.mkv; see Frames)
  inputs.jsonl       required for browser captures: every input event, on the frame clock
  hints.jsonl        optional: page data per frame (scroll, element boxes, computed styles)
  replay.json        required for browser captures: everything needed to reproduce the run
```

## manifest.json

```json
{
  "bundle_version": 1,
  "source": {"kind": "browser", "url": "https://example.com/", "browser": "Chrome 1xx", "user_agent": "..."},
  "viewport": {"css_width": 1440, "css_height": 900, "device_pixel_ratio": 1},
  "frame_size_px": [1440, 900],
  "clock": {"mode": "virtual", "fps": 120, "frame_count": 1200, "frame_times_ms": "uniform"},
  "frames": {"format": "png", "color_space": "srgb", "lossless": true},
  "recorder": {"name": "...", "version": "...", "commit": "..."},
  "notes": ""
}
```

- **`source.kind`** is `browser` (we drove the page) or `video` (only a video exists; see the last section).
- **`frame_times_ms`** is `"uniform"` (frame *n* is at *n* × 1000/fps) or a list with one time per frame.

## Frames

- **Lossless only.** Normal video compression smears edges and shifts colours, which ruins sub-pixel and easing measurements. Two formats are allowed:
  - PNG per frame;
  - one `frames.mkv` in FFV1, a lossless video codec, for long captures.
- **Full device resolution and sRGB.** No scaling.
- **Every frame, in order.** No dropped or duplicated frames. If any frame is missing, the recorder must fail rather than fill the gap.

## Clock: the most important rule

**Capture on a frozen, stepped clock, not in real time.** The page's time advances exactly 1/fps between frames, and every animation system must see the same time: CSS, Web Animations, `requestAnimationFrame`, the GSAP ticker, video. A real-time recording drops frames and has uneven gaps, and that alone breaks timing and easing measurements.

- **In Chrome**, step frames with the DevTools Protocol's frame control in headless mode (`HeadlessExperimental.beginFrame`), or with virtual time (`Emulation.setVirtualTimePolicy`).
  - `beginFrame` needs Chromium launched with `--enable-begin-frame-control --run-all-compositor-stages-before-draw --disable-new-content-rendering-timeout`.
  - These flags are only a suggestion. The recorder may use any method that passes the tests below, because the tests are the contract.
- **Record the raw `document.timeline.currentTime` for every frame** as `timeline_ms` in `hints.jsonl`. It proves the clock really stepped. The timeline starts at navigation, so frame 0 is usually above 0 after warmup. Check differences from frame 0, not absolute values.
- **Real-time capture is allowed only as a fallback.** Set `clock.mode: "realtime"`, give `frame_times_ms` as a list of measured times, and expect lower accuracy.

**Make the page deterministic.** Freeze `Date.now()` / `performance.now()` to the frame clock and seed `Math.random`, using a script injected before page load. Wait for fonts and network idle before frame 0. Record network responses (HAR) so a replay serves exactly the same assets.

## inputs.jsonl

One event per line. Coordinates are in CSS px, and `frame` is the frame *after which* the event is dispatched.

```json
{"frame": 0,  "type": "pointermove", "x": 720, "y": 450}
{"frame": 30, "type": "wheel", "x": 720, "y": 450, "deltaX": 0, "deltaY": 100, "deltaMode": 0}
{"frame": 90, "type": "pointerdown", "x": 300, "y": 200, "button": 0}
{"frame": 91, "type": "pointerup",   "x": 300, "y": 200, "button": 0}
{"frame": 95, "type": "keydown", "key": "Tab", "code": "Tab"}
```

- **Use real input events** (e.g. DevTools `Input.dispatchMouseEvent` with `mouseWheel`), never `window.scrollTo`. Smooth-scroll libraries such as Lenis and Locomotive ignore programmatic scrolling, and the site then moves differently from how a person sees it.
- **Hover paths need many pointer moves.** Send at least one per frame while the pointer moves, so hover effects trigger the way they do for a person.

## hints.jsonl (optional, but valuable)

Page data for one frame per line. The analyser uses it to find and separate layers, and as a cross-check. **Hints are never the measurement:** canvas, WebGL, video and pseudo-elements don't appear in them.

```json
{"frame": 0, "timeline_ms": 1834.2, "scroll": [0, 0],
 "elements": [{"id": "main>section:nth-of-type(2)>h1", "tag": "h1", "text": "Hello",
               "rect": [120, 300, 640, 96], "transform": "matrix(1, 0, 0, 1, 0, 40)",
               "opacity": 0.35, "clip_path": "inset(0 0 40% 0)", "filter": "none"}]}
```

- **`id` must stay the same for the same element in every frame.** A DOM path or a `data-` attribute works.
- **Include only elements that are visible or have changed.** That keeps the file small.

## replay.json

Everything the analyser needs to run the page again under the same conditions. It first replays the original, to check the recorder is deterministic. It then replays its own generated code in place of the original animations.

```json
{"url": "https://example.com/", "viewport": {"css_width": 1440, "css_height": 900, "device_pixel_ratio": 1},
 "fps": 120, "frame_count": 1200, "warmup": {"wait_fonts": true, "network_idle_ms": 500},
 "init_script": "freeze-clock-and-seed.js", "random_seed": 1, "fixed_date": "2026-01-01T00:00:00Z",
 "network": "capture.har", "inputs": "inputs.jsonl",
 "override": null}
```

`override` is filled in by the analyser to swap our generated animation code into the same harness. It is either `null`, meaning replay the original page, or one of:

- `{"kind": "script", "path": "generated.js"}`: load the original page, disable its own animations, then inject this script.
- `{"kind": "html", "path": "generated.html"}`: replace the document with this file.

## Tests a recorder must pass

1. **Deterministic.** Recording the same page twice with the same inputs gives identical frames (zero pixel difference).
2. **Known motion.** A synthetic test page with a known GSAP timeline must give, per frame:
   - element positions in `hints.jsonl` within 0.01 px of the true values;
   - `timeline_ms[n] − timeline_ms[0]` within ±0.05 ms of n × 1000/fps. The tolerance is ±0.2 ms when the page isn't `crossOriginIsolated`: Chromium then moves each time by up to 0.1 ms, and this is the difference of two.
3. **Smooth-scroll site.** A Lenis smooth-scroll page must scroll when driven by `wheel` events.

## Video-only captures

If only a video exists, set `source.kind: "video"` and give the frames and the container's frame times. Omit `inputs`, `hints` and `replay`. The analyser then works from pixels alone, estimating scroll from the page layer and detecting the cursor. It cannot check its result by replaying, so expect lower accuracy.
