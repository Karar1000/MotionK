"""Is the TRUTH the minimum? Gather the solver's evidence (outline + crease matches) AT THE GROUND-TRUTH POSE of a
synthetic shot and report the signed offsets. A healthy cue is unbiased at the truth (|signed| < 0.1 px); a biased
cue pulls the solve away from the truth no matter how good the tracks are.

usage: python dev/cost_at_gt.py <synthetic run.json>      (the run.json written by synth.make, next to gt_<name>.npy)
Solver options come from the run.json's solve.params (e.g. edge_pick, edge_snap); --compare also tries the old and
new crease matchers side by side.  Exit code 1 if any cue is biased by more than --tol px (default 0.1)."""
import sys, os, json, argparse, numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import build
from motiontrack.camera import rodrigues
from motiontrack.solve.scene import Scene


def signed_offsets(sc, so, terms):
    """Median over frames of the per-frame median signed residual n.(uv - c), and of |residual|."""
    sg, ab, n = [], [], 0
    for f, T in enumerate(terms):
        if T is None:
            continue
        K = sc.Km(f, None)
        Xc = so.s * so.deform(T.X, T.li, T.lw, None) @ so.R[f].T + so.t[f]
        uv = Xc[:, :2] / Xc[:, 2:3] * [K[0, 0], K[1, 1]] + [K[0, 2], K[1, 2]]
        r = ((uv - T.obs) * T.n).sum(1)
        sg.append(np.median(r)); ab.append(np.median(np.abs(r))); n += len(r)
    return (float(np.median(sg)), float(np.median(ab)), n) if sg else (np.nan, np.nan, 0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('run')
    ap.add_argument('--search', type=float, default=4.0, help='edge search radius (px) used for crease matching')
    ap.add_argument('--tol', type=float, default=0.1)
    ap.add_argument('--compare', action='store_true')
    a = ap.parse_args()
    cfg, cam, sobjs, anchors, gray, frames = build(a.run)
    params = json.load(open(a.run)).get('solve', {}).get('params', {})
    out_dir = os.path.dirname(os.path.abspath(a.run))
    for so in sobjs:                                   # put every object at its TRUE pose
        gt = np.load(os.path.join(out_dir, f'gt_{so.name}.npy'))
        P = [cam.pose_from_world_rows(i, gt[i]) for i in range(len(gt))]
        so.R = np.array([rodrigues(p[0]) for p in P]); so.t = np.array([p[1] for p in P])
    variants = [('config', params)]
    if a.compare:
        variants = [('old: strongest, raster', dict(params, edge_pick='strongest', edge_snap=False)),
                    ('new: nearest, snapped', dict(params, edge_pick='nearest', edge_snap=True))]
    bad = False
    for label, prm in variants:
        sc = Scene(sobjs, cam.K, gray=gray, focal=False, log=lambda *x, **k: None, **prm)
        sc.region = False; sc.edge_search = a.search
        for so in sobjs:
            sc.update_sil(so); sc.update_edges(so)
            for cue, terms in (('outline', so.sil), ('crease', so.edge)):
                s, m, n = signed_offsets(sc, so, terms)
                flag = 'BIASED' if abs(s) > a.tol else 'ok'
                bad |= abs(s) > a.tol and label != 'old: strongest, raster'
                print(f'{label:24s} {so.name:8s} {cue:8s} signed {s:+.3f} px   |err| {m:.3f} px   n={n:6d}   {flag}')
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
