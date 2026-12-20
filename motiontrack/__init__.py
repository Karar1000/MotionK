"""motiontrack: model-based motion capture from video.

Video/frames in -> per-frame motion out. Nothing in here knows about Houdini or any
project; project conventions live in `motiontrack.export.*`.

Pipeline (3D rigid objects with a mesh):
    frames.FrameSource     read video file or image sequence at a working resolution
    camera.Camera          pinhole camera, OpenCV convention, per-frame K and extrinsics
    segment                foreground masks (colour key) split into objects
    tracks.klt_tracks      long 2D feature tracks (pyramidal LK, forward-backward checked)
    mesh.MeshObject        mesh + raycaster (embree) + rim/silhouette helpers
    rigid3d                lift tracks to 3D, sequential PnP + silhouette refine,
                           then bundle adjustment over all frames
    motion_io              generic motion JSON (4x4 per object per frame + quality)
    curves                 smoothing / key reduction (easing fit for code export)
    export.houdini         pose params for a Houdini transform node with fixed pivot

2D models (screen recordings, UI/website elements) reuse frames/tracks/curves and
solve a similarity/affine/homography per element instead of a mesh pose
(see planar2d.py).
"""
import os as _os
import sys as _sys
# The solver does thousands of small dense solves (6F x 6F). A multi-threaded BLAS makes each one up to ~300x slower
# (thread wake-up per call: 104 ms vs 0.34 ms for 180x180 on a 20-thread CPU), so default OpenBLAS to one thread.
# Set OPENBLAS_NUM_THREADS yourself to override. MKL is left alone (torch uses it).
_user_set = 'OPENBLAS_NUM_THREADS' in _os.environ
_os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')      # takes effect if NumPy is imported after this
_BLAS_LIMIT = None
if not _user_set and 'numpy' in _sys.modules:
    # NumPy was imported first, so its OpenBLAS already read the environment: limit it at runtime instead
    try:
        from threadpoolctl import ThreadpoolController as _TC
        _BLAS_LIMIT = _TC().select(internal_api='openblas').limit(limits=1)   # kept referenced on purpose
    except ImportError:
        pass
__version__ = "0.1"
