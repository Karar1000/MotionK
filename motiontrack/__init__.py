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
__version__ = "0.1"
