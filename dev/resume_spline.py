"""Rerun only the continuous-time (spline) finish from a saved per-frame joint solve: minutes instead of a full run.
usage: python dev/resume_spline.py configs/beat3.json cache/b3/solve_perframe_prev.npz"""
import sys, os, json, time, numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import build
from motiontrack.camera import rodrigues, rvec_of
from motiontrack.solve.scene import Scene
cfgp, prev = sys.argv[1], sys.argv[2]
cfg0 = json.load(open(cfgp)); scfg = cfg0.get('solve', {}); sch = scfg.get('schedule', {})
t0 = time.time()
cfg, cam, sobjs, anchors, gray, frames = build(cfgp, lattice=tuple(scfg['lattice']) if scfg.get('lattice') else None)
res = np.load(prev, allow_pickle=True)['results'].item()
for so in sobjs:
    r = res[so.name]
    so.R = np.array([rodrigues(v) for v in r['rv']]); so.t = r['tv'].copy()
    if so.lat is not None and r.get('lattice') is not None:
        so.lat.D = r['lattice'].copy(); so.refresh_mesh()
sc = Scene(sobjs, cam.K, gray=gray, focal=False, log=print, **scfg.get('params', {}))
_fr = [f for f in os.listdir(os.path.join(os.path.dirname(os.path.abspath(cfgp)), cfg.get('cache', 'cache'))) if f.startswith('frames_')]
sc.rgb = np.load(os.path.join(os.path.dirname(os.path.abspath(cfgp)), cfg.get('cache', 'cache'), _fr[0]))
sc.sig_track, sc.sig_sil, sc.gate, sc.edge_search = 1.5, 1.5, 10, 4
for so in sobjs:
    sc.lift(so); sc.update_sil(so); sc.intersect(so); sc.prune(so, 4)
sc._log_state('restored')
for so in sobjs:
    sc.spline_refine(so, sch.get('spline_step', 8), sch.get('spline_rounds', 3), scfg.get('edges', True),
                     region=sch.get('spline_region', False))
sc._log_state('spline')
for so in sobjs:
    dg = getattr(so, 'reg_diag', {})
    for lab, rng in (('clean f140-165', range(2, 28)), ('dust f175-200', range(37, 63))):
        v = np.array([dg[f] for f in rng if f in dg])
        if len(v):
            print(f'  region {so.name} {lab}: edge offset median {np.median(v[:, 0]):+.2f} px, |offset| {np.median(v[:, 1]):.2f} px, '
                  f'uncertainty {np.median(v[:, 2]):.2f} px, lines/frame {int(np.median(v[:, 3]))}')
out = {}
for so in sobjs:
    r = dict(res[so.name]); r.update(rv=np.array([rvec_of(R) for R in so.R]), tv=so.t.copy(), stats=sc.stats(so)); out[so.name] = r
sp = os.path.join(os.path.dirname(os.path.abspath(cfgp)), cfg.get('cache', 'cache'), 'solve.npz')
np.savez(sp, results=np.array(out, dtype=object), focal=1.0, history=np.array([]))
print(f'saved {sp} in {time.time() - t0:.0f}s')
