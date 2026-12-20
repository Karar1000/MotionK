"""Pinhole camera in OpenCV convention (x right, y down, z forward, pixel centres at integers).

Poses of objects are stored as object -> camera (rvec, tvec) acting on scale*X.
Helpers convert to/from world 4x4 matrices in row-vector convention (Houdini, USD).
"""
import numpy as np
import cv2

_D = np.diag([1.0, -1.0, -1.0])  # Houdini/USD/GL camera (looks down -Z, y up) <-> OpenCV


def rodrigues(r):
    return cv2.Rodrigues(np.asarray(r, np.float64).reshape(3, 1))[0]


def rvec_of(R):
    return cv2.Rodrigues(np.asarray(R, np.float64))[0].ravel()


class Camera:
    def __init__(self, K, R_wc, t_wc, W, H):
        """K: (F,3,3); R_wc,t_wc: world->camera per frame (F,3,3),(F,3); frame index = row."""
        self.K = np.asarray(K, np.float64)
        self.R_wc = np.asarray(R_wc, np.float64)
        self.t_wc = np.asarray(t_wc, np.float64)
        self.W, self.H = int(W), int(H)

    @classmethod
    def from_gl_rows(cls, C_rows, W, H, tan_half_x, tan_half_y):
        """C_rows: (F,4,4) camera->world, row vectors (Houdini/USD), camera looks down -Z.
        tan_half_x/y: tan of half the horizontal/vertical field of view (aperture/2/focal)."""
        C_rows = np.asarray(C_rows, np.float64)
        F = len(C_rows)
        Rcw = np.transpose(C_rows[:, :3, :3], (0, 2, 1))  # column form cam->world rotation
        tcw = C_rows[:, 3, :3]
        R_wc = np.einsum('ij,fkj->fik', _D, Rcw)  # D @ Rcw^T
        t_wc = -np.einsum('fij,fj->fi', R_wc, tcw)
        K = np.array([[W / (2 * tan_half_x), 0, W / 2 - 0.5],
                      [0, H / (2 * tan_half_y), H / 2 - 0.5],
                      [0, 0, 1]])
        return cls(np.repeat(K[None], F, 0), R_wc, t_wc, W, H)

    def resized(self, W, H):
        sx, sy = W / self.W, H / self.H
        K = self.K.copy()
        K[:, 0, 0] *= sx; K[:, 1, 1] *= sy
        K[:, 0, 2] = (K[:, 0, 2] + 0.5) * sx - 0.5
        K[:, 1, 2] = (K[:, 1, 2] + 0.5) * sy - 0.5
        return Camera(K, self.R_wc, self.t_wc, W, H)

    # ---- object pose <-> world matrix -------------------------------------------------
    def world_rows(self, i, rvec, tvec, scale):
        """object->camera pose at frame index i -> 4x4 object->world, row-vector convention."""
        Rc = rodrigues(rvec)
        Rw = self.R_wc[i].T @ Rc
        tw = self.R_wc[i].T @ (np.asarray(tvec) - self.t_wc[i])
        M = np.eye(4)
        M[:3, :3] = (scale * Rw).T
        M[3, :3] = tw
        return M

    def pose_from_world_rows(self, i, M):
        A = np.asarray(M)[:3, :3].T
        s = np.cbrt(np.linalg.det(A))
        Rw = A / s
        U, _, Vt = np.linalg.svd(Rw)
        Rw = U @ Vt
        Rc = self.R_wc[i] @ Rw
        t = self.R_wc[i] @ np.asarray(M)[3, :3] + self.t_wc[i]
        return rvec_of(Rc), t, s


def project(K, Rc, t, Xs):
    """Xs: (n,3) already scaled object points. Returns uv (n,2), depth (n,)."""
    Xc = Xs @ Rc.T + t
    z = Xc[:, 2]
    uv = (Xc[:, :2] / z[:, None]) * [K[0, 0], K[1, 1]] + [K[0, 2], K[1, 2]]
    return uv, z
