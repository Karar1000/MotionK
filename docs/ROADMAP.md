# MotionK speed and architecture plan

**Goal:** a full shot solved in seconds, not minutes, with exactly the same accuracy. The method gets frozen in Python first, then rebuilt as a C++ core that a Python front end drives.

## Where we are

Timings for a 79-frame, two-object shot at 1080p on an RTX 4080:

| Stage | Time | Runs on |
|---|---|---|
| Point tracking (CoWTracker + AllTracker) | ~10 min, cached | GPU (PyTorch/CUDA) |
| Joint solve (`solve/scene.py`) | ~12–14 min | CPU (numpy, frame by frame) |
| Spline finish | ~4 min | CPU |
| Review / export | ~2 min | CPU |

The heavy maths underneath is already compiled code: PyTorch/CUDA, Embree (C++), OpenCV (C++) and numpy/BLAS. The slow part is **our solver loop**. It visits frames one by one in Python and rebuilds outlines and correspondences on the CPU each iteration. That is how it's written, not a limit of the language.

## Phase 0: cheap wins and a shareable test suite (days)

1. **Profile first.** Run `py-spy record -- python track3d.py ...` to confirm the hotspots before changing anything. The expected ones are:
   - per-frame silhouette ray casting (80–120 ms × frames × iterations);
   - k-d tree correspondence searches;
   - repeated cost evaluations in the Levenberg–Marquardt line search;
   - dense 6F×6F normal equations.
2. **Parallelise across frames.**
   - Silhouettes and correspondences are independent per frame, and Embree is thread-safe, so use a thread pool.
   - Expected gain: 4–8× on the outline steps.
3. **Distance transforms instead of k-d trees.**
   - Compute a distance transform once per frame of the image contour, with its argmin. Each correspondence lookup then becomes a single array read.
4. **Procedural test scene in the repo.**
   - The synthetic harness (`validate/synth.py`) currently renders our private mesh.
   - Add a generated mesh (bevelled planks, a chair leg) so anyone can run the full ground-truth test with no private data.
   - Add `tests/` with pass thresholds:
     - rotation < 0.3°;
     - position < 1 mm;
     - reprojection < 1 px.

## Phase 1: GPU solver in PyTorch (1–2 weeks)

**Target:** full joint solve under 1 minute; spline finish under 10 seconds.

1. **Everything as batched tensors.**
   - Per-frame poses (F×6), tracks (N×F×2), anchors (N×3), lattice (L×3).
   - Every residual for every frame is computed in one call. Jacobians come from our analytic forms (already written) or `torch.func.jacrev` + `vmap`.
2. **Silhouettes on the GPU.**
   - Rasterise the mesh with nvdiffrast, PyTorch3D or a small CUDA/Warp kernel. That's about 1 ms per frame for 340k triangles at 1080p.
   - Take the occluding outline from the depth/ID buffer. This replaces the per-frame CPU ray casting.
3. **Correspondences on the GPU.** GPU distance transforms of the image contours, plus gathers.
4. **Region term on the GPU.** Correspondence lines are already vectorised, so they port directly to tensor gathers.
5. **Sparse-aware normal equations.**
   - Per-frame 6×6 blocks plus band coupling from the smoothness prior: use batched Cholesky or a banded solve.
   - In the spline stage, solve directly in control-point space, which is a small dense system.
6. **Same interface.** Selected with `"backend": "torch"` in the shot config. The CPU path stays as the reference.
7. **Acceptance:**
   - Synthetic accuracy matches the CPU path within 0.05° / 0.1 mm.
   - Real-shot metrics (IoU, track/outline error) are unchanged.
   - Same keys to within 0.01° / 0.05 mm.

## Phase 2: C++ core with Ceres (product; after the method freezes)

**When:** once the region-based term is validated and we've decided whether the continuous-time spline replaces per-frame poses from the start. Until then, Python stays the place to invent.

**Shape of it:**

- **`motionk_core`, a C++20 library:**
  - **Camera and lens models.**
  - **Mesh and silhouettes:** Embree for rays and a CUDA (or Vulkan) rasteriser for outlines.
  - **Residuals as Ceres cost functions with autodiff Jets:**
    - `TrackReprojection`;
    - `OutlinePointToLine`;
    - `CreaseEdge`;
    - `RegionCorrespondenceLine`;
    - `SplineSmoothness`;
    - `ShapeLatticePrior`.
  - **Poses** on SE(3) through `ceres::Manifold`, using Sophus.
  - **Continuous-time trajectories** as cumulative cubic B-splines on SE(3), as in Basalt and Tirado & Civera 2022.
  - **Robust losses:** Cauchy and Huber.
  - **Solver:** sparse Schur complement (`SPARSE_SCHUR`), with anchors eliminated like points in bundle adjustment.
- **Python bindings (pybind11).** The Python front end keeps:
  - shot configs;
  - the learned point trackers (PyTorch);
  - exporters (Houdini, and later CSS/GSAP);
  - review videos and reports.
- **Plugins later.** A C++ core makes Houdini (HDK), Nuke, Blender and After Effects plugins practical, which is how GeoTracker, SynthEyes and DLR's trackers ship.
- **Acceptance:** the same regression suite as Phase 1, with results matching the Python reference within tolerance. Expected speed: real-time or close to it per frame, and seconds for a full-shot batch solve.

## Parallel tracks (any time)

- **Region-based outline evidence** (`update_region`): validate it on the synthetic harness, then on dusty real frames against the mask outlines.
- **Spline from the start:** solve in continuous time from the first joint iteration, not only as a final stage.
- **Pin tool:** a small web UI. Click a frame point and the matching mesh point, scrub the overlay, re-solve.
- **Website motion capture:** analysis-by-synthesis in a real browser. See the README roadmap.
- **Own models:** train a proposal network on unlimited synthetic renders from our own harness. It proposes the motion; the solver above refines it.

## How to help

Pick a numbered item, open an issue saying you're on it, and keep the synthetic tests passing. Speed work must not change the numbers.
