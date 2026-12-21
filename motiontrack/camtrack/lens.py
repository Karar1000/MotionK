"""The lens model for camera tracking (P21): focal length plus radial distortion.

Real lenses bend straight lines: outwards (barrel, k1 < 0; wide and action cameras) or inwards
(pincushion, k1 > 0). This is the Brown radial model as OpenCV and COLMAP's RADIAL camera write it. With
x = (X/Z, Y/Z) and r = |x|, the pixel is centre + f x (1 + k1 r^2 + k2 r^4). Square pixels, centre of
distortion at the image centre, pixel centres at integers.

Each step that needs a perfect lens (essential matrix, homography, PnP, triangulation) gets undistorted
pixels: where the same ray would land through a distortion-free lens of the same focal length.
"""
import math
from dataclasses import dataclass, replace

import cv2
import numpy as np


@dataclass(frozen=True)
class Lens:
    f: float                 # focal length, px
    W: int
    H: int
    k1: float = 0.0
    k2: float = 0.0

    @property
    def K(self):
        return np.array([[self.f, 0.0, self.W / 2 - 0.5], [0.0, self.f, self.H / 2 - 0.5], [0.0, 0.0, 1.0]])

    @property
    def centre(self):
        return np.array([self.W / 2 - 0.5, self.H / 2 - 0.5])

    @property
    def perfect(self):
        return self.k1 == 0.0 and self.k2 == 0.0

    @property
    def fov_deg(self):
        """Horizontal field of view of the actual picture, distortion included."""
        edge = self.undistort(np.array([[self.W - 0.5, self.H / 2 - 0.5]]))[0, 0] - self.centre[0]
        return math.degrees(2 * math.atan(edge / self.f))

    def with_(self, **kw):
        return replace(self, **kw)

    def r_max(self):
        """Largest undistorted radius the model holds for: beyond it the picture would fold back."""
        # d/dr of r (1 + k1 r^2 + k2 r^4) = 1 + 3 k1 q + 5 k2 q^2, q = r^2
        roots = np.roots([5 * self.k2, 3 * self.k1, 1.0]) if not self.perfect else np.zeros(0)
        q = [float(v.real) for v in roots if abs(v.imag) < 1e-12 and v.real > 0]
        return math.sqrt(min(q)) if q else math.inf

    def distort(self, px):
        """Perfect-lens pixels -> pixels of this lens."""
        x = (np.asarray(px, float) - self.centre) / self.f
        q = np.sum(x * x, axis=-1, keepdims=True)
        return self.centre + self.f * x * (1 + q * (self.k1 + self.k2 * q))

    def undistort(self, px):
        """Pixels of this lens -> perfect-lens pixels (nan stays nan). Pixels no ray can reach are held at
        the edge of what the model covers."""
        px = np.asarray(px, float)
        if self.perfect:
            return px.copy()
        x = (px - self.centre) / self.f
        rd = np.linalg.norm(x, axis=-1, keepdims=True)
        top = self.r_max()
        r = np.minimum(rd, top)
        for _ in range(30):                                  # Newton on r (1 + k1 r^2 + k2 r^4) = rd
            q = r * r
            slope = np.maximum(1 + q * (3 * self.k1 + 5 * self.k2 * q), 1e-6)
            step = (r * (1 + q * (self.k1 + self.k2 * q)) - rd) / slope
            r = np.clip(r - step, 0.0, top)
            if not np.nanmax(np.abs(step), initial=0.0) > 1e-13:
                break
        return self.centre + self.f * x * np.where(rd > 1e-12, r / np.maximum(rd, 1e-12), 1.0)

    def undistort_image(self, img, interpolation=cv2.INTER_CUBIC):
        """The picture as a perfect lens of the same focal length would have taken it (the plate to match
        a CG camera against)."""
        g = np.stack(np.meshgrid(np.arange(self.W), np.arange(self.H)), -1).astype(float)
        m = self.distort(g).astype(np.float32)
        return cv2.remap(img, m[..., 0], m[..., 1], interpolation)

    def offset_px(self, other, n=9):
        """How far apart two lenses put the same ray: (median, max) pixels over an n x n grid of the frame.
        Focal and distortion errors can cancel each other; this is what is left."""
        g = np.stack(np.meshgrid(np.linspace(0, self.W - 1, n), np.linspace(0, self.H - 1, n)), -1).reshape(-1, 2)
        rays = (self.undistort(g) - self.centre) / self.f
        d = np.linalg.norm(other.distort(other.centre + other.f * rays) - g, axis=1)
        return float(np.median(d)), float(d.max())
