"""End-to-end website motion analyser with re-render check loop (P7).

Pipeline:
  1. Measure per-layer properties from a Capture Bundle v1 (hints.jsonl + frames/*.png).
  2. Fit curves (named GSAP/CSS easings or cubic-bezier) and detect sibling staggers.
  3. Emit animation.css, animation.gsap.js, and override.js (+ motion.motionk.json, the P13 spec).
  4. Re-render via P6 replay_bundle(..., override=override.js) and score pixel + rect error.
  5. If error exceeds tolerance, tighten fit (force exact cubic-bezier) and re-score.

CLI usage:
    python -m motiontrack.web.analyser <bundle_dir> [out_dir] [--no-verify]
"""
import argparse
import json
import os
from pathlib import Path

import cv2
import numpy as np

from .codegen import emit_css, emit_gsap, emit_override_js
from .fit import fit_layers
from .measure import measure_layers
from .recorder import replay_bundle


def score_bundles(ref_dir, test_dir, target_ids=None):
    """Compare rendered PNG frames and hints.jsonl element rects between two Capture Bundles."""
    ref_dir = os.path.abspath(ref_dir)
    test_dir = os.path.abspath(test_dir)
    manifest = json.loads(Path(os.path.join(ref_dir, 'manifest.json')).read_text(encoding='utf-8'))
    n_frames = int(manifest['clock']['frame_count'])

    frame_maes = []
    frame_max_diffs = []
    for i in range(n_frames):
        a = cv2.imread(os.path.join(ref_dir, 'frames', f'{i:06d}.png'), cv2.IMREAD_COLOR)
        b = cv2.imread(os.path.join(test_dir, 'frames', f'{i:06d}.png'), cv2.IMREAD_COLOR)
        if a is None or b is None:
            raise FileNotFoundError(f'Missing frame {i:06d}.png in {ref_dir} or {test_dir}')
        d = np.abs(a.astype(np.float32) - b.astype(np.float32))
        frame_maes.append(float(d.mean()))
        frame_max_diffs.append(float(d.max()))

    # Compare hints.jsonl rects, opacity, and active timing per element over time
    fps = float(manifest['clock']['fps'])
    dt_ms = 1000.0 / fps
    rect_errs = []
    opacity_errs = []
    per_el_acc = {}
    ref_hints_p = os.path.join(ref_dir, 'hints.jsonl')
    tst_hints_p = os.path.join(test_dir, 'hints.jsonl')
    if os.path.isfile(ref_hints_p) and os.path.isfile(tst_hints_p):
        ref_rows = [json.loads(l) for l in Path(ref_hints_p).read_text(encoding='utf-8').splitlines() if l.strip()]
        tst_rows = [json.loads(l) for l in Path(tst_hints_p).read_text(encoding='utf-8').splitlines() if l.strip()]
        for fi, (ra, rb) in enumerate(zip(ref_rows, tst_rows)):
            by_id_b = {e['id']: e for e in rb.get('elements', ())}
            for ea in ra.get('elements', ()):
                eid = ea['id']
                if target_ids is not None and eid not in target_ids:
                    continue
                eb = by_id_b.get(eid)
                if eb is None:
                    continue
                da = np.asarray(ea['rect'], dtype=np.float64)
                db = np.asarray(eb['rect'], dtype=np.float64)
                rerr = float(np.max(np.abs(da - db)))
                oerr = abs(float(ea.get('opacity', 1.0)) - float(eb.get('opacity', 1.0)))
                rect_errs.append(rerr)
                opacity_errs.append(oerr)
                acc = per_el_acc.setdefault(eid, {
                    'rect_errs': [], 'opacity_errs': [], 'ref_rects': [], 'tst_rects': [], 'frames': [],
                })
                acc['rect_errs'].append(rerr)
                acc['opacity_errs'].append(oerr)
                acc['ref_rects'].append(da)
                acc['tst_rects'].append(db)
                acc['frames'].append(fi)

    def _first_motion_ms(rects, frames):
        if len(rects) < 2:
            return 0.0
        base = rects[0]
        for r, f in zip(rects[1:], frames[1:]):
            if float(np.max(np.abs(r - base))) > 0.25:
                return f * dt_ms
        return 0.0

    per_element = {}
    for eid, acc in per_el_acc.items():
        t_ref = _first_motion_ms(acc['ref_rects'], acc['frames'])
        t_tst = _first_motion_ms(acc['tst_rects'], acc['frames'])
        per_element[eid] = {
            'frames_matched': len(acc['frames']),
            'rect_err_median_px': float(np.median(acc['rect_errs'])),
            'rect_err_max_px': float(np.max(acc['rect_errs'])),
            'opacity_err_max': float(np.max(acc['opacity_errs'])),
            'timing_err_ms': float(abs(t_ref - t_tst)),
        }

    return {
        'pixel_mae_mean': float(np.mean(frame_maes)) if frame_maes else 0.0,
        'pixel_mae_max': float(np.max(frame_maes)) if frame_maes else 0.0,
        'pixel_max_diff': float(np.max(frame_max_diffs)) if frame_max_diffs else 0.0,
        'rect_err_median_px': float(np.median(rect_errs)) if rect_errs else 0.0,
        'rect_err_max_px': float(np.max(rect_errs)) if rect_errs else 0.0,
        'opacity_err_max': float(np.max(opacity_errs)) if opacity_errs else 0.0,
        'per_element': per_element,
    }


def analyse_bundle(bundle_dir, out_dir=None, *, verify=True, max_iters=2, px_tol=0.5):
    """Analyse a Capture Bundle v1, emit CSS/GSAP/override code, and optionally run the re-render check loop."""
    bundle_dir = os.path.abspath(bundle_dir)
    out_dir = os.path.abspath(out_dir or os.path.join(bundle_dir, 'analysis'))
    os.makedirs(out_dir, exist_ok=True)

    measured = measure_layers(bundle_dir, sample_colors=True)

    best_result = None
    for it in range(max_iters):
        # First pass prefers concise named easings; subsequent passes tighten with exact cubic-bezier
        force_bezier = it > 0
        tol = px_tol if it == 0 else px_tol * 0.25
        program = fit_layers(measured, px_tol=tol, force_bezier=force_bezier)

        css_code = emit_css(program)
        gsap_code = emit_gsap(program)
        override_js = emit_override_js(program)

        override_path = os.path.join(out_dir, 'override.js')
        Path(os.path.join(out_dir, 'animation.css')).write_text(css_code, encoding='utf-8')
        Path(os.path.join(out_dir, 'animation.gsap.js')).write_text(gsap_code, encoding='utf-8')
        Path(override_path).write_text(override_js, encoding='utf-8')

        score = None
        if verify and os.path.isfile(os.path.join(bundle_dir, 'replay.json')):
            verify_dir = os.path.join(out_dir, f'verify_iter_{it}')
            replay_bundle(bundle_dir, verify_dir, override={'kind': 'script', 'path': override_path})
            animated_ids = {tw['target'] for tw in program['tweens']}
            score = score_bundles(bundle_dir, verify_dir, target_ids=animated_ids or None)

        result = {
            'iteration': it,
            'program': program,
            'score': score,
            'files': {
                'css': os.path.join(out_dir, 'animation.css'),
                'gsap': os.path.join(out_dir, 'animation.gsap.js'),
                'override_js': override_path,
            },
        }
        best_result = result
        if score is None or score['rect_err_max_px'] <= px_tol:
            break

    Path(os.path.join(out_dir, 'analysis.json')).write_text(json.dumps(best_result, indent=2), encoding='utf-8')
    # P13: the same result as a MotionK spec document (all measured samples + fitted curves + structure)
    from .. import spec as _spec
    from ..spec.web import from_web as _from_web
    spec_path = os.path.join(out_dir, 'motion.motionk.json')
    _spec.save(_from_web(measured, best_result['program']), spec_path)
    best_result['files']['spec'] = spec_path
    return best_result


def main(argv=None):
    ap = argparse.ArgumentParser(description='MotionK website analyser (Capture Bundle v1 -> CSS/GSAP + re-render check)')
    ap.add_argument('bundle_dir', help='Path to Capture Bundle v1 directory')
    ap.add_argument('out_dir', nargs='?', default=None, help='Output directory (default: <bundle_dir>/analysis)')
    ap.add_argument('--no-verify', action='store_true', help='Skip P6 re-render verification loop')
    ap.add_argument('--px-tol', type=float, default=0.5, help='Target max element rect error in px')
    args = ap.parse_args(argv)

    res = analyse_bundle(args.bundle_dir, args.out_dir, verify=not args.no_verify, px_tol=args.px_tol)
    n_tw = len(res['program']['tweens'])
    n_sg = len(res['program']['staggers'])
    print(f'Analysed {args.bundle_dir}: {n_tw} tweens, {n_sg} staggers (iter {res["iteration"]})')
    if res['score'] is not None:
        s = res['score']
        print(f'Re-render score: rect median {s["rect_err_median_px"]:.3f}px, max {s["rect_err_max_px"]:.3f}px, '
              f'pixel MAE {s["pixel_mae_mean"]:.3f}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
