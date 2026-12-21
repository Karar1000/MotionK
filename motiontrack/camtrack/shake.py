"""Camera shake (P21). Split a solved camera path into the operator's intended move and the shake on
top of it. Describe the shake as a reusable profile, and put a profile onto any other camera.

This follows established practice:
- Blender's Camera Shakify replays shakes captured from real handheld footage, with scale and speed.
- Unity Cinemachine noise profiles layer low, mid and high frequencies per axis. Handheld shake is
  mostly rotation.

The pieces:
- **Split.** A zero-phase low-pass (Butterworth, forward and backward) of the path at `cutoff_hz`
  gives the intent: quaternions (sign-continuous, renormalised) and positions. Within half a cutoff
  period of either end, no smoother can tell shake from intent (a spline was tried: just as bad, and
  worse inside), so profiles keep only the frames inside that margin. The shake is
  intent^-1 * camera, in the camera's own GL axes (x right, y up, z back):
  - pitch is about x, yaw is about y, roll is about z (degrees);
  - translation is along x, y, z (scene units).
- **Profile.** Per axis: RMS, peak, dominant frequency and spectrum (Welch PSD). The raw shake samples
  are kept as well, so a replay is exact.
- **Apply.** Either replay the captured samples (time-scaled by `speed`, scaled by `amplitude`,
  looped with a crossfade), or synthesise new shake with the same spectrum (random phases, seeded),
  so a long shot never repeats.

Camera paths here are camera->world rotations in GL axes (F,3,3) and camera centres (F,3), the form
the spec and the DCCs use. `from_opencv` converts a solve.
"""
import math
import numpy as np
from scipy.signal import butter, filtfilt, welch

from ..spec.rigid import quat_from_matrix, matrix_from_quat, continuous

AXES = ('pitch', 'yaw', 'roll', 'x', 'y', 'z')
_D = np.diag([1.0, -1.0, -1.0])


def from_opencv(R_wc, t_wc):
    """OpenCV world->camera -> (GL camera->world rotations, camera centres)."""
    Rcw = np.einsum('fji,jk->fik', R_wc, _D)          # R_wc^T @ D
    c = -np.einsum('fji,fj->fi', R_wc, t_wc)
    return Rcw, c


def to_opencv(Rcw, c):
    R_wc = np.einsum('ij,fkj->fik', _D, Rcw)          # D @ Rcw^T
    t_wc = -np.einsum('fij,fj->fi', R_wc, c)
    return R_wc, t_wc


def _rotvec(R):
    """(F,3,3) -> (F,3) rotation vectors (radians)."""
    R = np.asarray(R)
    cos = np.clip((np.trace(R, axis1=1, axis2=2) - 1) / 2, -1, 1)
    th = np.arccos(cos)
    v = np.stack([R[:, 2, 1] - R[:, 1, 2], R[:, 0, 2] - R[:, 2, 0], R[:, 1, 0] - R[:, 0, 1]], 1)
    s = np.where(th < 1e-9, 2.0, 2 * np.sin(np.maximum(th, 1e-12)) / np.maximum(th, 1e-12))
    return v / s[:, None]


def _expmap(v):
    """(F,3) rotation vectors (radians) -> (F,3,3)."""
    v = np.asarray(v, float)
    th = np.linalg.norm(v, axis=1)
    k = v / np.maximum(th, 1e-12)[:, None]
    K = np.zeros((len(v), 3, 3))
    K[:, 0, 1], K[:, 0, 2], K[:, 1, 0] = -k[:, 2], k[:, 1], k[:, 2]
    K[:, 1, 2], K[:, 2, 0], K[:, 2, 1] = -k[:, 0], -k[:, 1], k[:, 0]
    return np.eye(3)[None] + np.sin(th)[:, None, None] * K + (1 - np.cos(th))[:, None, None] * (K @ K)


def lowpass(x, fps, cutoff_hz, order=2):
    """Zero-phase Butterworth low-pass along axis 0 (odd extension at the ends, so the path keeps its
    end positions and end velocities)."""
    x = np.asarray(x, float)
    nyq = fps / 2.0
    if cutoff_hz >= nyq:
        return x.copy()
    b, a = butter(order, cutoff_hz / nyq)
    pad = min(3 * max(len(a), len(b)) * 4, len(x) - 1)
    return filtfilt(b, a, x, axis=0, padtype='odd', padlen=pad)


def split(Rcw, c, fps, cutoff_hz=0.8):
    """Path -> (intent rotations (F,3,3), intent centres (F,3), shake rotation (F,3) degrees
    [pitch, yaw, roll], shake translation (F,3) in camera axes)."""
    q = continuous(np.array([quat_from_matrix(R) for R in Rcw]))
    qi = lowpass(q, fps, cutoff_hz)
    qi /= np.linalg.norm(qi, axis=1, keepdims=True)
    Ri = np.array([matrix_from_quat(v) for v in qi])
    ci = lowpass(c, fps, cutoff_hz)
    rot = np.degrees(_rotvec(np.einsum('fji,fjk->fik', Ri, Rcw)))      # Ri^T Rcw, camera axes
    tr = np.einsum('fji,fj->fi', Ri, c - ci)                             # Ri^T (c - ci)
    return Ri, ci, rot, tr


def edge_frames(fps, cutoff_hz):
    """Frames at each end where the split is unreliable: half a cutoff period."""
    return int(math.ceil(fps / (2.0 * cutoff_hz)))


def profile(Rcw, c, fps, cutoff_hz=0.8, units='m', translation_reliable=True, name='shake', source=None,
            trim_ends=True):
    """Measure a shake profile from a camera path (see module docstring). With trim_ends the first and
    last edge_frames() are left out, since the split can't be trusted there."""
    _, _, rot, tr = split(Rcw, c, fps, cutoff_hz)
    m = edge_frames(fps, cutoff_hz) if trim_ends else 0
    if trim_ends and len(rot) - 2 * m < max(16, int(fps)):
        raise ValueError(f'shot too short for a shake profile at {cutoff_hz} Hz: need more than '
                         f'{2 * m + max(16, int(fps))} frames, or a higher cutoff')
    rot, tr = rot[m:len(rot) - m], tr[m:len(tr) - m]
    data = np.c_[rot, tr]
    F = len(data)
    nper = int(min(F, max(16, round(2 * fps))))
    axes = {}
    for k, name_ in enumerate(AXES):
        y = data[:, k]
        hz, p = welch(y - y.mean(), fs=fps, nperseg=nper)
        above = hz >= cutoff_hz
        dom = float(hz[above][np.argmax(p[above])]) if np.any(above) and np.any(p[above] > 0) else None
        axes[name_] = dict(rms=float(np.sqrt(np.mean(y ** 2))), peak=float(np.max(np.abs(y))),
                           dominant_hz=dom, psd=dict(hz=hz.tolist(), power=p.tolist()))
    return dict(kind='motionk.camera_shake', version=1, name=name, fps=float(fps), cutoff_hz=float(cutoff_hz),
                units=dict(rotation='deg', translation=units), translation_reliable=bool(translation_reliable),
                duration_s=F / fps, trimmed_frames_each_end=m, axes=axes, samples=dict(rotation_deg=rot.tolist(), translation=tr.tolist()),
                source=source or {})


def _replay(prof, n, fps, speed=1.0, offset_s=0.0, fade_s=0.5):
    """Captured shake resampled onto n frames at `fps`, played `speed` times as fast, looped with a
    crossfade when the shot outlasts the capture."""
    s = np.c_[np.asarray(prof['samples']['rotation_deg']), np.asarray(prof['samples']['translation'])]
    src_fps = prof['fps']
    L = len(s)
    t = (offset_s + np.arange(n) / fps * speed) * src_fps
    if t.min() >= 0 and t.max() <= L - 1 + 1e-9:           # the capture is long enough: play it as it is
        i0 = np.minimum(np.floor(t).astype(int), L - 1)
        a = (t - i0)[:, None]
        return (1 - a) * s[i0] + a * s[np.minimum(i0 + 1, L - 1)]
    fade = int(min(L // 3, round(fade_s * src_fps)))
    if fade > 1:                                           # loop: last `fade` frames blend into the first
        w = np.linspace(0, 1, fade)[:, None]
        loop = s[:L - fade].copy()
        loop[:fade] = (1 - w) * s[L - fade:] + w * s[:fade]
    else:
        loop = s
    P = len(loop)
    i0 = np.floor(t).astype(int)
    a = (t - i0)[:, None]
    return (1 - a) * loop[i0 % P] + a * loop[(i0 + 1) % P]


def synthesise(prof, n, fps, seed=0, speed=1.0):
    """Fresh shake with the profile's spectrum and RMS per axis: random phases (seeded), so it never repeats."""
    rng = np.random.default_rng(seed)
    out = np.zeros((n, 6))
    m = 1 << int(math.ceil(math.log2(max(2 * n, 64))))
    hz = np.fft.rfftfreq(m, d=1.0 / fps)
    for k, name_ in enumerate(AXES):
        ax = prof['axes'][name_]
        # playing `speed` times as fast moves every frequency up by `speed`
        src_hz = np.asarray(ax['psd']['hz']) * speed
        amp = np.sqrt(np.interp(hz, src_hz, np.asarray(ax['psd']['power']), left=0.0, right=0.0))
        amp[hz < prof['cutoff_hz'] * speed * 0.5] = 0.0
        spec = amp * np.exp(1j * rng.uniform(0, 2 * np.pi, len(hz)))
        y = np.fft.irfft(spec, m)[:n]
        y -= y.mean()
        rms = np.sqrt(np.mean(y ** 2))
        out[:, k] = y * (ax['rms'] / rms if rms > 0 else 0.0)
    return out


def apply(Rcw, c, prof, fps, amplitude=1.0, speed=1.0, mode='replay', seed=0, offset_s=0.0,
          rotation=True, translation=True):
    """Put a shake profile onto a camera path. The path is taken as the intended move: shake is
    composed in the camera's own axes, R = R_path * exp(shake), c = c_path + R_path * shake_t."""
    n = len(Rcw)
    sh = (_replay(prof, n, fps, speed, offset_s) if mode == 'replay' else synthesise(prof, n, fps, seed, speed))
    sh = sh * amplitude
    if not rotation:
        sh[:, :3] = 0
    if not translation or not prof.get('translation_reliable', True):
        sh[:, 3:] = 0
    R = np.einsum('fij,fjk->fik', Rcw, _expmap(np.radians(sh[:, :3])))
    c2 = np.asarray(c, float) + np.einsum('fij,fj->fi', Rcw, sh[:, 3:])
    return R, c2


def summary(prof):
    a = prof['axes']
    rot = ', '.join(f'{k} {a[k]["rms"]:.3f} deg' for k in ('pitch', 'yaw', 'roll'))
    u = prof['units']['translation']
    tr = ', '.join(f'{k} {a[k]["rms"]:.4g} {u}' for k in ('x', 'y', 'z'))
    dom = ', '.join(f'{k} {a[k]["dominant_hz"]:.2g} Hz' for k in AXES if a[k]['dominant_hz'])
    return f'shake RMS: {rot}; {tr}. Dominant: {dom}'
