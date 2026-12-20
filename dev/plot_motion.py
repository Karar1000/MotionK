"""Velocity plot per part (old per-frame solve vs new): stutter/shake shows as zig-zags."""
import sys, os, numpy as np, matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot as plt
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from motiontrack.camera import rodrigues, rvec_of
old = np.load(sys.argv[1], allow_pickle=True)['results'].item(); new = np.load(sys.argv[2], allow_pickle=True)['results'].item()
def vel(r, key=''):
    rv, tv = r['rv' + key], r['tv' + key]; R = np.array([rodrigues(v) for v in rv])
    return np.array([np.degrees(rvec_of(R[i + 1] @ R[i].T)) for i in range(len(R) - 1)]), np.diff(tv, axis=0) * 1000
fig, ax = plt.subplots(4, 3, figsize=(18, 13)); x = np.arange(138.5, 216)
for j, n in enumerate(old):
    (wo, vo), (wn, vn) = vel(old[n]), vel(new[n])
    for c in range(3):
        a = ax[2 * j, c]; a.plot(x, wo[:, c], color='0.7', lw=1.5, label='old per-frame'); a.plot(x, wn[:, c], 'r', lw=1.5, label='new')
        a.set_title(f'{n} rotation speed about cam {"xyz"[c]} (deg/frame)'); a.axhline(0, color='k', lw=0.5); a.set_xlim(138, 216)
        a = ax[2 * j + 1, c]; a.plot(x, vo[:, c], color='0.7', lw=1.5); a.plot(x, vn[:, c], 'b', lw=1.5)
        a.set_title(f'{n} move speed along cam {"xyz"[c]} (mm/frame)'); a.axhline(0, color='k', lw=0.5); a.set_xlim(138, 216)
        mid = slice(7, 68)   # f145-205: zoom on the slow middle, where shake is visible
        for rr, (A, B) in ((2 * j, (wo, wn)), (2 * j + 1, (vo, vn))):
            lo, hi = min(A[mid, c].min(), B[mid, c].min()), max(A[mid, c].max(), B[mid, c].max()); pad = 0.15 * (hi - lo) + 1e-3
            ax[rr, c].set_ylim(lo - pad, hi + pad)
    ax[0, 0].legend()
plt.tight_layout(); plt.savefig(sys.argv[3], dpi=60); print('saved', sys.argv[3])
