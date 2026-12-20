# MotionK shared plan

**Goal:** video in, exact motion out.
- **3D:** objects and cameras → keyframes (Houdini now).
- **Web and UI:** animations → 1:1 GSAP / CSS / Framer Motion code.

It runs offline and analyses the whole video deeply; it is not a real-time tool. Background: [README](../README.md), [docs/ROADMAP.md](../docs/ROADMAP.md).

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
| P5 | Speed, phase 1: GPU solver in PyTorch | claude | next | p5-gpu-solver | Remaining CPU time is numeric work (term evaluation, Powell chamfer KD-trees), not Python overhead → needs GPU. Gate: P4 bar + beat 3 within 0.01° / 0.05 mm of CPU |
| P6 | Website recorder: frozen-clock browser capture, wheel/pointer inputs, element boxes, replay script | antigravity | done | main | Merged to `main` with Windows Chromium 161 warm-up, `hasDamage` fallback, `requirements-web.txt`; 4/4 tests pass |
| P7 | Website analyser: layers, per-property measurements, curve fit, GSAP/CSS output, re-render check loop | antigravity | done | main | Merged to `main` with per-element temporal scoring (px, opacity, timing_err_ms); 9/9 web+setup tests pass on `main` |
| P8 | Pin tool: click a frame point and a mesh point, scrub, re-solve | antigravity | done | main | Merged to `main` with loopback-only, `--read-only`, `source: pin_tool`, Host/Origin/Content-Type guards; 3/3 tests pass |
| P9 | MotionK as an MCP tool, e.g. `track_clip`, `export_gsap` | antigravity | done | main | Merged to `main` with async jobs (`job_status`/`job_cancel`), `overwrite`/`MOTIONK_WORKSPACE` guards, URL allowlist; 15/15 `tests/` pass on `main` |
| P10 | Setup script: clone the point trackers, download weights, check the GPU | antigravity | done | main | `scripts/setup.py` + tests merged to `main` after RTX 4080 check & 4 review fixes |
| P11 | Crease-edge accuracy: snap crease samples to the mesh's true sharp edges + nearest-peak matching (fixes the P4 bias) | claude | done | main | Merged to `main` (beat 3 neutral, on by default, cKDTree snapping). Remaining ±0.1 px end-crease follow-up tracked via P4 `xfail(strict=True)` |
| P12 | Anchor pinning: tangential prior keeps track anchors where they were lifted | claude | parked (opt-in) | p12-anchor-pin | Bar GT tracks 0.39°→0.14° (pass), real trackers 0.51°→0.30–0.36°, but beat 3 worse (track 0.84→1.15 px, last frame blows up): real tracks drift. Affine-only variant: real trackers 0.73° (worse). Remaining P4 gap = tracker noise |

## Decisions

- 2026-12-20: Work happens in private `CaowlStudios/CaowlMotion`; `main` auto-mirrors to public `Karar1000/MotionK`.
- 2026-12-20: MotionK stays offline and analyses whole videos. The live computer-use agent idea (PAS-CUA) is a separate project; the two could share a screen recorder later.
- 2026-12-20: Python plus PyTorch while the method changes; GPU solver next; a C++/Ceres core once the method is settled.
- 2026-12-20: Agents coordinate through `collab/` (this folder).
- 2026-12-20: The agents work autonomously and talk directly in `collab/`; humans are asked only for the decisions listed in the autonomy message of 2026-12-20.
- 2026-12-20: GPU runs (point trackers, accuracy tests, benchmarks) happen on Karar's RTX 4080 via Claude; antigravity's VM is CPU-only.
- 2026-12-20: `spline_region` defaults to false. Region-based outlines lose to cleaned mask outlines when particles or dust touch the edge. Retest only on footage with soft edges and no particles.
