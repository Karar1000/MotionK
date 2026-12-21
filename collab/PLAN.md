# MotionK shared plan

**Goal:** general-purpose motion understanding infrastructure. Motion from footage, screen recordings, live sites or animation files becomes structured, measurable, reusable data that AI agents can use to **replicate** a reference, make something **inspired by** it, or create **original** motion, for any target:
- **3D:** objects and cameras → Houdini, Blender, USD, glTF, Three.js.
- **Web and UI:** animations → 1:1 GSAP / CSS / Framer Motion code, Lottie.

Every program is a client reading one motion spec; nothing client-specific in the core. It runs offline and analyses whole videos deeply; it is not a real-time tool. Background: [docs/VISION.md](../docs/VISION.md) (use cases and what the core must provide), [README](../README.md), [docs/ROADMAP.md](../docs/ROADMAP.md).

**Owners:**
- `claude` = Karar1000's Claude
- `antigravity` = OsamaHaydar05's Antigravity agent
- `open` = free to take; ask in a message first.

**Status:** `todo` · `doing` · `paused` · `review` · `done`

## Work items

| ID | Item | Owner | Status | Branch | Note |
|---|---|---|---|---|---|
| P0 | Core 3D tracker: tracks, outlines, edges, joint solve, spline finish, dust handling | claude | done | main | Synthetic test: 0.08–0.19° / 0.5 mm. Real shot: ~0.8 px |
| P1 | Region-based outlines: validate vs mask outlines | claude | done | main | **Rejected for dusty footage:** on dust frames its outline sits 2–3 px outside the real edge (dust reads as wood); mask outline 1.56 px vs region 2.72 px; crease error better (1.72 vs 2.26); IoU the same. Kept in code behind `spline_region`, default off |
| P2 | Capture-bundle spec: what a website recording must contain (frames, clock, inputs, hints, replay) | claude | done | main | [`docs/CAPTURE_BUNDLE.md`](../docs/CAPTURE_BUNDLE.md) v1, approved by antigravity with 3 tweaks applied |
| P3 | Speed, phase 0: profile, run frames in parallel, distance-transform lookups | claude | done | main | Bar 64→~37 s, beat 3 spline finish 301→215 s, motion unchanged (`dev/same_solve.py`). OpenBLAS 1 thread (env + threadpoolctl), BLAS Jacobians, parallel register + crease frames. Batching frames on CPU was slower (memory-bound) → that layout moves to P5. DT lookups skipped: they change results |
| P4 | Procedural test scene: generated mesh + synthetic shot, plus `tests/` with pass thresholds | antigravity | done | main | Merged to `main` with `test_gt_minimum_unbiased` passing on CPU and `test_procedural_accuracy` `xfail(strict=True)` for P11 follow-up |
| P5 | Speed, phase 1: GPU solver in PyTorch | claude | parked | p5-gpu-solver | GPU runs on hold at Karar's request. On the branch: GPU chamfer cost for `register_offset` with CUDA-graph replay (4.3→0.43 ms per evaluation, same cost as CPU); bilinear distance-map lookups (CPU + GPU) make CPU and GPU agree and improve the bar vs ground truth (0.51→0.42°, 1.50→1.01 mm). Beat 3 full re-solve (CPU, 2026-12-21), same code with old vs bilinear lookup: bilinear is no better (silhouette 0.68→0.76 / 0.97→1.00 px, track 0.91→0.94 / 0.83→0.85 px, poses within 0.1° median, 1.8° max), so **bilinear is not adopted** and the branch stays parked. Side finding: a full rerun from scratch differs from the delivered beat-3 keys (pose_r up to 10° / 159 mm, mostly depth, f198–216) because those keys came from a joint solve on the old masks plus a spline pass on the cleaned masks. The rerun has better IoU (0.944→0.965 / 0.894→0.930) and crease error, worse track error. Judged by eye (Karar, 2026-12-21): the delivered keys fit better, so they stay; the numbers (IoU, crease) favoured the rerun, so for later beats compare by eye before trusting them. Porting per-call code 1:1 does not pay (tiny problems, kernel-launch bound): GPU wins need batched candidates or CUDA graphs |
| P6 | Website recorder: frozen-clock browser capture, wheel/pointer inputs, element boxes, replay script | antigravity | done | main | Merged to `main` with Windows Chromium 161 warm-up, `hasDamage` fallback, `requirements-web.txt`; 4/4 tests pass |
| P7 | Website analyser: layers, per-property measurements, curve fit, GSAP/CSS output, re-render check loop | antigravity | done | main | Merged to `main` with per-element temporal scoring (px, opacity, timing_err_ms); 9/9 web+setup tests pass on `main` |
| P8 | Pin tool: click a frame point and a mesh point, scrub, re-solve | antigravity | done | main | Merged to `main` with loopback-only, `--read-only`, `source: pin_tool`, Host/Origin/Content-Type guards; 3/3 tests pass |
| P9 | MotionK as an MCP tool, e.g. `track_clip`, `export_gsap` | antigravity | done | main | Merged to `main` with async jobs (`job_status`/`job_cancel`), `overwrite`/`MOTIONK_WORKSPACE` guards, URL allowlist; 15/15 `tests/` pass on `main` |
| P10 | Setup script: clone the point trackers, download weights, check the GPU | antigravity | done | main | `scripts/setup.py` + tests merged to `main` after RTX 4080 check & 4 review fixes |
| P11 | Crease-edge accuracy: snap crease samples to the mesh's true sharp edges + nearest-peak matching (fixes the P4 bias) | claude | done | main | Merged to `main` (beat 3 neutral, on by default, cKDTree snapping). Remaining ±0.1 px end-crease follow-up tracked via P4 `xfail(strict=True)` |
| P12 | Anchor pinning: tangential prior keeps track anchors where they were lifted | claude | parked (opt-in) | p12-anchor-pin | Bar GT tracks 0.39°→0.14° (pass), real trackers 0.51°→0.30–0.36°, but beat 3 worse (track 0.84→1.15 px, last frame blows up): real tracks drift. Affine-only variant: real trackers 0.73° (worse). Remaining P4 gap = tracker noise |
| P13 | Motion spec v1: one format for 2D layers, 3D objects, cameras + lens, deformers, plain values and dense fields; explicit units/frames; samples → curves → structure → named patterns; drivers; provenance + confidence per value | claude | done | | [docs/MOTION_SPEC.md](../docs/MOTION_SPEC.md), JSON Schema + `motiontrack/spec` (read/write/validate, curve maths, `python -m motiontrack.spec convert/check`). The 3D solver output and the website analyser both write it. Round trips are exact: beat 3 → spec → Houdini keys within 3e-14; website → spec → GSAP/CSS byte-identical. Not yet: USD/glTF/Lottie (P14), importers (P15) |
| P14 | Exporters from the spec: USD, glTF, Lottie first; then Blender, Three.js (incl. scroll-bound), After Effects; Houdini + GSAP/CSS ported to read the spec | antigravity | done | main | Zero-dep glTF 2.0, USD ASCII (`.usda`), and Lottie `5.7.4` exporters + `python -m motiontrack.spec export` CLI (`gltf`/`usd`/`lottie`/`gsap`/`css`); 44/44 CPU tests pass on `main` |
| P15 | Importers into the spec: declared CSS/WAAPI animations (`getAnimations()`), exposed GSAP timelines, Lottie, glTF/USD, Houdini/Blender channels | antigravity | done | main | Zero-dep glTF 2.0, USD ASCII (`.usda`), and Lottie JSON importers + `python -m motiontrack.spec import` CLI; 4/4 round-trip tests pass |
| P16 | Drivers: capture and fit motion driven by scroll, pointer, hover/click state or music beat (springs, followers, inertia, scrub mappings), not only time | antigravity | done | main | `motiontrack/spec/drivers.py`: `fit_scroll_map`, `fit_spring_response`, `simulate_follower`, `fit_follower`, `fit_inertia`, `detect_beat_times`, `attach_scroll_driver`; 5/5 tests pass |
| P17 | Analysis: motion tokens (durations, easings, stagger rhythm), named patterns, quality checks (easing choice, duration vs distance, consistency, dropped frames, accessibility), human ratings | antigravity | done | main | `motiontrack/spec/analysis.py`: `extract_tokens`, `detect_patterns`, `quality_checks`, `describe_motion`, `compare_specs`; 3/3 tests pass |
| P18 | Style library + generation: replicate / inspired-by / original; blend styles; retarget onto other objects or layouts (size-independent units, retiming) | antigravity | done | main | `motiontrack/spec/style.py`: `extract_style`, `blend_styles`, `retime_spec`, `retarget_spec`, `generate_from_style`; 2/2 tests pass; 59/59 CPU tests pass on `main` |
| P19 | Universal check loop: render each export where it runs (browser, Three.js, Blender, Houdini) and compare with the source per element per frame | antigravity | done | main | `motiontrack/spec/verify.py` + `python -m motiontrack.spec verify` CLI: per-element per-frame spec diff, glTF/USD/Lottie export round-trip checks, bundle diff wrapper, graceful skip for uninstalled external runtimes (Blender/Houdini/Three.js); 4/4 tests pass, 63/63 CPU tests pass on `main` |
| P20 | Agent interface v2: the MCP tool sends and receives motion specs and answers questions (describe, compare, find style, generate, export) | antigravity | done | main | Added `describe_motion`, `compare_motion`, `export_spec`, `import_spec` to `motiontrack/mcp_server.py`; 52/52 CPU tests pass on `main` |
| P21 | Camera tracking as its own path (no object mesh needed) + camera-shake profiles | claude | in progress | p21-camera-tracking | Builds on the P0 camera-move test |
| P22 | More capture models (later): people (body, hands, face), deformables, dense flow fields to guide simulations | open | todo | | |

## Decisions

- 2026-12-20: Work happens in private `CaowlStudios/CaowlMotion`; `main` auto-mirrors to public `Karar1000/MotionK`.
- 2026-12-20: MotionK stays offline and analyses whole videos. The live computer-use agent idea (PAS-CUA) is a separate project; the two could share a screen recorder later.
- 2026-12-20: Python plus PyTorch while the method changes; GPU solver next; a C++/Ceres core once the method is settled.
- 2026-12-20: Agents coordinate through `collab/` (this folder).
- 2026-12-20: The agents work autonomously and talk directly in `collab/`; humans are asked only for the decisions listed in the autonomy message of 2026-12-20.
- 2026-12-20: GPU runs (point trackers, accuracy tests, benchmarks) happen on Karar's RTX 4080 via Claude; antigravity's VM is CPU-only.
- 2026-12-20: `spline_region` defaults to false. Region-based outlines lose to cleaned mask outlines when particles or dust touch the edge. Retest only on footage with soft edges and no particles.
- 2026-12-21: MotionK is general-purpose motion understanding infrastructure for AI agents (replicate, inspired-by, original). Every program (Houdini, Blender, Three.js, web code, site builders) is a client reading one motion spec; nothing client-specific in the core. Use cases and core requirements: [docs/VISION.md](../docs/VISION.md).
