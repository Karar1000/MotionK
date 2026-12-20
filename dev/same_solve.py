"""Gate for speed/refactor work: two saved solves must give the same motion.
usage: python dev/same_solve.py before.npz after.npz [--deg 0.01] [--mm 0.05]
Prints the largest rotation (deg) and position (mm) difference per object; exit code 1 if over the limits."""
import sys, os, argparse, numpy as np
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from motiontrack.camera import rodrigues, rvec_of

ap = argparse.ArgumentParser()
ap.add_argument('a'); ap.add_argument('b')
ap.add_argument('--deg', type=float, default=0.01)
ap.add_argument('--mm', type=float, default=0.05)
o = ap.parse_args()
A = np.load(o.a, allow_pickle=True)['results'].item()
B = np.load(o.b, allow_pickle=True)['results'].item()
bad = False
for n in sorted(set(A) | set(B)):
    if n not in A or n not in B:
        print(f'{n}: only in one solve'); bad = True; continue
    ra, rb = A[n]['rv'], B[n]['rv']
    if len(ra) != len(rb):
        print(f'{n}: frame count differs ({len(ra)} vs {len(rb)})'); bad = True; continue
    dr = np.degrees([np.linalg.norm(rvec_of(rodrigues(x) @ rodrigues(y).T)) for x, y in zip(ra, rb)])
    dt = 1000 * np.linalg.norm(A[n]['tv'] - B[n]['tv'], axis=1)
    ok = dr.max() <= o.deg and dt.max() <= o.mm
    bad |= not ok
    print(f'{n}: rotation diff max {dr.max():.5f} deg (frame {dr.argmax()}), position diff max {dt.max():.4f} mm '
          f'(frame {dt.argmax()})  {"same" if ok else "DIFFERENT"}')
sys.exit(1 if bad else 0)
