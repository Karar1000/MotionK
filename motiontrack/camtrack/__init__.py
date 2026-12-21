"""Camera tracking without an object mesh (P21): structure from motion on point tracks
(`sfm.solve_camera`), a Y-up world and scale (`sfm.align_world`), camera-shake profiles
(`shake.profile` / `shake.apply`), tracks from video frames (`features.klt_tracks`), a lens hint from
straight lines (`focal.vanishing_focal`), and ground-truth shots for testing (`synth.make_shot`)."""
from .sfm import solve_camera, align_world, camera_centres, focal_of_fov, focal_of_lens
from .lens import Lens
from . import features, focal, shake, synth
