"""End-to-end tests for the P7 website motion analyser (record -> measure -> fit -> emit -> replay -> score)."""
import os
import sys
from pathlib import Path

import numpy as np

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from motiontrack.web.analyser import analyse_bundle
from motiontrack.web.fit import _cubic_bezier_eval, fit_property_curve
from motiontrack.web.recorder import record_page


def test_cubic_bezier_overshoot_fit():
    """Verify the general cubic-bezier optimizer recovers an overshoot curve accurately."""
    t = np.linspace(0.0, 500.0, 31)
    y = 10.0 + 200.0 * _cubic_bezier_eval(t / 500.0, 0.17, 0.89, 0.32, 1.28)
    fit = fit_property_curve(t, y, tol=0.25)
    assert fit is not None
    assert fit['ease'] == 'cubic-bezier'
    assert fit['max_err'] < 0.1, f'Expected < 0.1 px error on custom bezier, got {fit["max_err"]:.4f}'


def test_analyse_single_element_roundtrip(tmp_path):
    """Record a synthetic ease-in-out + opacity animation, analyse, emit CSS/GSAP, replay, and score."""
    html = tmp_path / 'single.html'
    html.write_text("""<!doctype html>
<html>
<head>
<style>
  body { margin: 0; background: #0f172a; overflow: hidden; }
  #card {
    position: absolute; left: 30px; top: 40px; width: 80px; height: 80px;
    background: #38bdf8; will-change: transform, opacity;
  }
</style>
</head>
<body>
  <div id="card"></div>
  <script>
    const el = document.getElementById('card');
    function easeInOutCubic(p) {
      return p < 0.5 ? 4 * p * p * p : 1 - Math.pow(-2 * p + 2, 3) / 2;
    }
    function tick() {
      const t = performance.now();
      const p = Math.min(1, Math.max(0, (t - 100) / 400));
      const e = easeInOutCubic(p);
      el.style.transform = `translate3d(${240 * e}px, ${60 * e}px, 0px)`;
      el.style.opacity = String(0.2 + 0.8 * p);
      requestAnimationFrame(tick);
    }
    requestAnimationFrame(tick);
  </script>
</body>
</html>
""", encoding='utf-8')

    bundle_dir = tmp_path / 'bundle'
    record_page(html.as_uri(), bundle_dir, fps=60, frame_count=37, viewport=(480, 260))

    res = analyse_bundle(bundle_dir, tmp_path / 'analysis', verify=True, px_tol=0.5)
    tweens = {(tw['target'], tw['prop']): tw for tw in res['program']['tweens']}

    assert ('#card', 'tx') in tweens
    assert ('#card', 'ty') in tweens
    assert ('#card', 'opacity') in tweens
    assert tweens[('#card', 'tx')]['ease'] == 'power2.inOut'
    assert tweens[('#card', 'opacity')]['ease'] == 'linear'
    assert abs(tweens[('#card', 'tx')]['delay_ms'] - 100.0) <= 20.0
    assert abs(tweens[('#card', 'tx')]['duration_ms'] - 400.0) <= 20.0

    css = Path(res['files']['css']).read_text(encoding='utf-8')
    gsap = Path(res['files']['gsap']).read_text(encoding='utf-8')
    assert '@keyframes' in css and '#card' in css
    assert 'gsap.timeline()' in gsap and 'power2.inOut' in gsap

    score = res['score']
    assert score is not None
    assert score['rect_err_max_px'] < 0.5, f'Re-render rect max err too high: {score}'
    assert score['pixel_mae_mean'] < 1.0, f'Re-render pixel MAE too high: {score}'
    # P13: the spec written next to the code validates, and rebuilds the same GSAP
    from motiontrack import spec
    from motiontrack.spec.web import to_program
    from motiontrack.web.codegen import emit_gsap
    doc = spec.load(res['files']['spec'])
    assert spec.validate(doc) == []
    assert all(ok for _, _, ok in spec.check_fit(doc).values())
    assert emit_gsap(to_program(doc)) == gsap
    el_score = score['per_element']['#card']
    assert el_score['rect_err_max_px'] < 0.5
    assert el_score['opacity_err_max'] < 0.02
    assert el_score['timing_err_ms'] <= 20.0


def test_analyse_staggered_cards(tmp_path):
    """Record 3 staggered sibling cards and verify stagger detection, GSAP stagger output, and re-render match."""
    html = tmp_path / 'stagger.html'
    html.write_text("""<!doctype html>
<html>
<head>
<style>
  body { margin: 0; background: #111827; overflow: hidden; }
  .card { position: absolute; left: 20px; width: 60px; height: 40px; background: #f59e0b; }
  #c1 { top: 20px; }
  #c2 { top: 80px; }
  #c3 { top: 140px; }
</style>
</head>
<body>
  <div id="c1" class="card"></div>
  <div id="c2" class="card"></div>
  <div id="c3" class="card"></div>
  <script>
    const ids = ['c1', 'c2', 'c3'];
    function easeOutCubic(p) { return 1 - Math.pow(1 - p, 3); }
    function tick() {
      const t = performance.now();
      ids.forEach((id, idx) => {
        const p = Math.min(1, Math.max(0, (t - idx * 100) / 300));
        const x = 180 * easeOutCubic(p);
        document.getElementById(id).style.transform = `translate3d(${x}px, 0px, 0px)`;
      });
      requestAnimationFrame(tick);
    }
    requestAnimationFrame(tick);
  </script>
</body>
</html>
""", encoding='utf-8')

    bundle_dir = tmp_path / 'bundle_stagger'
    record_page(html.as_uri(), bundle_dir, fps=60, frame_count=34, viewport=(400, 220))

    res = analyse_bundle(bundle_dir, tmp_path / 'analysis_stagger', verify=True, px_tol=0.5)
    staggers = res['program']['staggers']
    assert len(staggers) >= 1, f'Expected stagger group, got {staggers}'
    sg = staggers[0]
    assert sg['targets'] == ['#c1', '#c2', '#c3']
    assert abs(sg['stagger_ms'] - 100.0) <= 20.0

    gsap = Path(res['files']['gsap']).read_text(encoding='utf-8')
    assert 'stagger:' in gsap

    score = res['score']
    assert score['rect_err_max_px'] < 0.5, f'Stagger re-render rect err too high: {score}'
    assert score['pixel_mae_mean'] < 1.0, f'Stagger re-render pixel MAE too high: {score}'
