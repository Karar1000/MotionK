# MotionK

**Motion in, structured motion data out.** MotionK is general-purpose motion understanding infrastructure. It turns the motion in footage, screen recordings, live websites or animation files into structured, measurable, reusable data that AI agents (and people) can use to:

- **replicate** a reference exactly;
- make something **inspired by** it;
- create **original** motion.

Every target program is a client:

- Houdini and Blender;
- USD and glTF;
- Three.js;
- GSAP / CSS / Framer Motion code;
- Lottie;
- site builders.

Use cases and what the core must provide: **[docs/VISION.md](docs/VISION.md)**.

**Working today:**

- **3D:** a model-based motion-capture solver. Give it a video, a 3D mesh of the object(s) and the camera. It solves each object's exact rotation, position and depth in every frame, then exports keyframes (Houdini). It works like a matchmove / object tracker (KeenTools GeoTracker, SynthEyes object tracking), built from current research and fitted to a whole shot at once.
- **Web:** a frozen-clock website recorder and analyser. It measures every element's motion, fits easing curves and staggers, emits GSAP / CSS, then re-renders the result to check it.

> **Where to work.** Development happens in the private repo `CaowlStudios/CaowlMotion`. Its `main` branch is copied automatically to the public [Karar1000/MotionK](https://github.com/Karar1000/MotionK) after every push, so never commit footage, client material or keys. Don't edit MotionK directly: each mirror overwrites it.

**Working together.** The shared plan and the message log between contributors and their AI agents are in [`collab/`](collab/): start with [`collab/PLAN.md`](collab/PLAN.md).

## Studio: the agent works, you steer

The agent opens a clip and tracks its camera. You watch it in a local page, answer its questions and point at what is wrong. It gets that back as data and tries again.

- **Plug it into an agent** (Claude Code here; any MCP client works): `claude mcp add motionk -- python /path/to/MotionK/motiontrack/mcp_server.py`. Then: "Track the camera in clip.mp4 with MotionK."
- **Without an agent:** `python -m motiontrack.studio clip.mp4`
- **Websites:** `python -m motiontrack.studio https://example.com`, or give the agent the address. MotionK records the site, removes every script, and moves the bare page with only the motion it measured. Original and ours play side by side. Animations drawn on a canvas are included, WebGL and 2D: MotionK keeps the page's drawing commands and moves them with the values it measured. The score compares every frame, leaving out video and any canvas it could not copy (WebGPU, a video drawn on a 2D canvas); what is missing is said, with its size. Some sites refuse to run without a graphics card: set `MOTIONK_GPU=1`, or `--gpu` with `python -m motiontrack.web.replica` (tried on Windows only). If a site waits behind an "Enter" button, MotionK presses it, without sound if there is a choice; age checks, cookies and terms are left to you. The path of every point of a WebGL canvas can be written as a point cloud for Houdini or Blender: `python -m motiontrack.web.dots page.html dots.usdc`, or `dots: true` in `export_site`. The export is `motion.json` (what moves, when, how long, easing, stagger) and a page that plays it back as recorded; it does not react to your own scrolling yet.
- **What you can do in the page:** stick a test mark on the scene and see if it stays put, box off things that move by themselves, set the lens, leave notes on a spot, answer questions, approve a take.
- **What comes out:** the camera as a `.usda` file. Checked in Blender (within 0.01 px of the solve); not yet checked in Houdini, Maya or Unreal.

Nothing leaves your machine. First version: camera tracking only.

## Films: point at a reference, get your own film

For an agent that makes motion. Six tools, no fixed list of effects and nothing that blocks: it writes ordinary code and gets eyes, ears, a ruler and a renderer. In the same MCP server as above.

| Tool | What it does | Time |
|---|---|---|
| `motion_study` | Watches a link, file, web page or scene and returns the whole story: every shot, how it changes, pace, beat, colours, sound, with labelled boards | about 20 s for 30 s of film |
| `motion_look` | Any moments, sharp, in full or enlarged; several films side by side | 1-4 s |
| `motion_follow` | The exact path of one thing or of everything on screen: start, length, easing or spring, ready to paste | 3-12 s |
| `film_make` | Renders a `.html` page (CSS, GSAP, three.js, canvas) or a `.js` scene of our engine to video, with motion blur, sound and a report of what came out (cut-off or covered text, jumps, stills, drowned sounds, a picture of the sound). Can make only a part, or only the sound | a draft takes about as long as the film, a final 1 to 4 times that |
| `motion_compare` | Two films next to each other, in pictures and numbers | about 20 s |
| `film_guide` | How to write a scene ([the guide](motiontrack/film/GUIDE.md)) | |

By hand: `python -m motiontrack.eyes.study <link or file>`, `python -m motiontrack.film.make scene.html film.mp4 --draft`. Needs ffmpeg and Playwright's Chromium; the film engine wants a graphics card. A link is watched in a hidden browser; only the measurements and small boards are kept.

## Status (20 Dec 2026)

| Milestone | State |
|---|---|
| Core 3D object tracker | **Done**: validated on synthetic ground truth and a real shot |
| Smooth motion (continuous-time curve solve) | **Done** |
| Dust- and occlusion-robust outlines | **Done**: mask clean-up + per-frame trust |
| Region-based outline evidence (SRT3D/ICG style) | Built and tested; **off by default** (loses to cleaned mask outlines on dusty footage) |
| Pin tool (click a point in the frame to a point on the mesh, scrub, re-solve) | **Done** |
| Website motion capture (frozen-clock recorder, analyser, GSAP/CSS output, re-render check) | **Done**: first version |
| Motion from one website onto a different page (`motiontrack.web.transfer`): what starts each move, held and growing sections, hover, cursor; written as an editable table and a small player | First version: `python -m motiontrack.web.transfer https://example.com my_page.html out --check`; two real sites measured back on a page of our own |
| MotionK as an MCP tool for AI agents | **Done**: first version |
| Universal motion spec v1 ([docs/MOTION_SPEC.md](docs/MOTION_SPEC.md)): one JSON format for 3D objects, cameras, web layers, drivers and tokens; samples always kept, every simplified curve states its error | Done: the solver output and the website analyser write it, `python -m motiontrack.spec check` validates it |
| Camera tracking without any mesh (`motiontrack.camtrack.solve_camera`): path, focal length, lens distortion, tripod or moving, shake profiles | Solver works on rendered ground truth and first real shots; no export or CLI yet |
| Dense motion fields (`motiontrack.flow`): footage → velocity and confidence per grid cell, in the picture or in m/s on a plane with the camera's motion removed, exported as USD points with velocities to drive simulations | First version, CPU; tested on synthetic ground truth and tried on three real shots |
| Importers/exporters (USD, glTF, Lottie, Blender, Three.js), style analysis and library | Planned: [collab/PLAN.md](collab/PLAN.md) P14–P22 |
| Our own learned models | Planned |

### Results

**Synthetic test.** We render our mesh along known motion, with a wood texture that changes over time and added noise, then track it blind:

| | Median rotation error | Max rotation error | Position error | Image error |
|---|---|---|---|---|
| Part 1 | 0.19° | 0.30° | 0.5 mm | ~0.2 px |
| Part 2 | 0.08° | 0.26° | 0.6 mm | ~0.2 px |

**Real shot.** Two wooden parts turning while being sanded, 79 frames, 1080p work size:

| | Point-track reprojection | Outline error | IoU vs their mask |
|---|---|---|---|
| Part 1 | 0.84 px | 0.82 px | 0.94 |
| Part 2 | 0.69 px | 0.77 px | 0.89 |

- The IoU gap is real shape differences between our model and theirs, not pose error. The tool reports those differences automatically.
- The motion is smooth: no single-frame jumps. Sanding dust that hid the wood for about 35 frames is cleaned and bridged.

## How it works

1. **Masks.** A backdrop keyer places the edge where a pixel is half object. Dust or particle fringe is removed with the smallest morphological opening that makes the outline as smooth as a rigid part's (`segment.backdrop_key_mask`, `segment.clean_outline`).
2. **Point tracks.** Two learned long-range trackers, [CoWTracker](https://github.com/facebookresearch/cowtracker) and [AllTracker](https://github.com/aharley/alltracker), run on the same query points. A point is kept only where both agree within 1.5 px. On synthetic ground truth this halves the error of either tracker alone (`providers/consensus.py`).
3. **Exact outlines.** The occluding contour of the mesh comes from front/back-facing edge pairs, checked by a ray cast 1 px outside (`mesh.silhouette`).
4. **Joint solve** (`solve/scene.py`), Levenberg–Marquardt over all frames together, using:
   - point tracks re-triangulated onto the mesh from all their views;
   - model outline to image outline, both ways;
   - inner crease edges to image gradients (these measure spin about a part's long axis, which outlines can't see);
   - a shared slide/spin offset search;
   - an optional low-dimensional shape lattice that absorbs shape differences;
   - robust (Cauchy) weights throughout.
5. **Repair pass.** The solve re-runs from the best-fitting middle frame, which fixes ends that started on the mirror-image pose.
6. **Continuous-time finish** (`spline_refine`, [Tirado & Civera 2022](https://arxiv.org/abs/2201.10602)).
   - Each object's motion becomes a cubic B-spline. Its knots are dense in fast swings and sparse in slow drift, with no knots inside untrusted stretches.
   - Every frame's data then refines the spline's control points, so every frame is fitted while the motion stays smooth.
   - Per-frame trust = min(fit quality, outline cleanliness).
7. **Region-based outlines** (`update_region`, after [SRT3D](https://arxiv.org/abs/2110.12715) / ICG).
   - Short lines cross the model's projected outline. Foreground/background colour posteriors are learned from each frame, and a smooth step is fitted along each line.
   - Soft or dusty edges widen the estimate instead of biasing it.
   - *Built, not yet validated.*
8. **Exports and checks.**
   - Houdini keys with fixed pivots, round-trip asserted against `buildTransform`.
   - Reduced bezier keys.
   - An overlay video.
   - Per-frame IoU and track/outline/crease errors.
   - A shape-difference report.
   - Close-up check sheets of tips and edges.
   - A camera-move test: do the objects move, or does the camera?

## Repo layout

```
track3d.py              main pipeline: python track3d.py configs/<shot>.json [--stage masks|tracks|review]
review.py               overlay / review video helpers
configs/                shot configs (beat3.json = real shot example, synth.json = synthetic test)
motiontrack/
  camera.py             pinhole camera, GL/Houdini row-matrix conversions
  mesh.py               OBJ loading, embree ray casting, exact silhouettes, masks
  segment.py            backdrop keyer, contour sampling, dust clean-up
  providers/            point trackers (CoWTracker, AllTracker), consensus, query points
  model/                crease edges, shape lattice
  solve/scene.py        the joint solver (tracks, outlines, edges, region, spline finish)
  solve/smooth.py       robust B-spline fitting, adaptive knots, trust weights
  export/               Houdini keys, camera keys, key reduction / easing curves
  validate/             synthetic ground-truth harness, shape-difference report, check sheets
dev/                    debug and fast-iteration scripts (resume_spline.py reruns only the spline finish)
```

## Setup

```
pip install -r requirements.txt          # plus a CUDA build of PyTorch
pip install -r requirements-web.txt      # optional: website capture
pip install -r requirements-usd.txt      # optional: .usdc / .usdz and composed USD files
git clone https://github.com/facebookresearch/cowtracker third_party/cowtracker-main
git clone https://github.com/aharley/alltracker         third_party/alltracker-master
# model weights go in third_party/weights/ (cowtracker_model.pth, alltracker.pth): see each project's README
```

- Tested on Windows 11 with Python 3.14 and an RTX 4080.
- CoWTracker needs its VGGT / DepthAnything code. The provider includes a small shim that replaces xformers with PyTorch attention.

## Running

```
python track3d.py configs/beat3.json                # all stages (masks and tracks are cached)
python track3d.py configs/beat3.json --stage review # re-export keys/video/metrics from the saved solve
python dev/resume_spline.py configs/beat3.json <saved_perframe_solve.npz>   # rerun only the smooth finish (~4 min)
```

A shot config names:

- the frame range;
- the footage pattern;
- the camera (`.npz` of world matrices + field of view);
- the mesh and its part ids;
- initial poses;
- the objects;
- solver options.

`configs/beat3.json` is a full example. The footage, meshes and caches it points to are not in this repo.

Runtime for 79 frames × 2 objects:

- tracking: about 10 min, cached;
- joint solve: about 12–14 min;
- spline finish: about 4 min;
- review export: about 2 min.

## Speed and architecture plan

Short version:

1. **Now:** Python + PyTorch while the method is still changing.
2. **Next:** move the solver to the GPU in PyTorch, roughly 10–50× faster, so minutes become seconds.
3. **Product:** a C++ core with Ceres (like GeoTracker, SynthEyes and DLR's trackers), with Python as the front end.

Full plan, with phases and acceptance tests: **[docs/ROADMAP.md](docs/ROADMAP.md)**.

## Known limits / good places to improve

- **Speed.** The joint solve is CPU numpy, about 12 min. Moving `pose_lm` / `eval_term` to PyTorch on the GPU should make it 10–50× faster.
- **Region term.** `update_region` needs validation on the synthetic harness, then a comparison against mask outlines on real dusty frames.
- **Fast appearance change** (e.g. sanding) limits point tracks to about 10 frames each. Over longer spans, placement relies on outlines and edges.
- **Spline from the start.** The spline is currently only a final stage. Solving the whole thing in continuous time from the start would be cleaner.
- **Pins.** No UI yet for manual pins (click frame point → mesh point).

## Roadmap: website motion capture

The same engine works with layers instead of meshes and a browser as the renderer (analysis-by-synthesis):

1. Record the site with logged inputs: wheel-driven scroll, scripted pointer, virtual time.
2. Split it into layers with masks and point tracks.
3. Measure every layer's transform, opacity, colour, blur and clip edges per frame.
4. Fit accurate curves first, then search for the shortest animation program (easing, stagger, trigger) that stays within tolerance.
5. Emit code (CSS, WAAPI, GSAP, Framer Motion), render it in the same harness and score it per element. Repeat until it matches.

## Credits

Built on ideas and code from:

- CoWTracker (Meta)
- AllTracker (Harley et al.)
- CoTracker3 (Meta)
- SRT3D / ICG / M3T (DLR, Stoiber et al.)
- Tirado & Civera, continuous-time SE(3) B-splines
- KeenTools GeoTracker, for the workflow

Third-party code and weights are not included; see their own licenses.
