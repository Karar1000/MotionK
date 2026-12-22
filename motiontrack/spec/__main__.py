"""Command line: convert to, check and export MotionK spec documents.

    python -m motiontrack.spec convert out/b3_motion.json out/b3.motionk.json   # solver output -> spec
    python -m motiontrack.spec check out/b3.motionk.json                        # schema + rules + curve fits
    python -m motiontrack.spec export shot.motionk.json shot.gltf               # gltf | usd | lottie | gsap | css
    python -m motiontrack.spec verify shot.motionk.json --target gltf           # per-element per-frame check loop
"""
import argparse
import os
import sys

from . import load, save, validate, check_fit


def _infer_format(dst, reading=False):
    ext = os.path.splitext(dst)[1].lower()
    if reading and ext in ('.usdc', '.usdz'):
        return 'usd'
    return {
        '.gltf': 'gltf',
        '.usda': 'usd',
        '.usd': 'usd',
        '.lottie': 'lottie',
        '.json': 'lottie',
        '.css': 'css',
        '.js': 'gsap',
    }.get(ext)


def main(argv=None):
    ap = argparse.ArgumentParser(prog='python -m motiontrack.spec')
    sub = ap.add_subparsers(dest='cmd', required=True)
    c = sub.add_parser('convert', help='motiontrack/1 solver output -> MotionK spec')
    c.add_argument('src'); c.add_argument('dst')
    k = sub.add_parser('check', help='validate a spec document and measure every curve against its samples')
    k.add_argument('path')
    e = sub.add_parser('export', help='export a MotionK spec document to glTF, USD, Lottie, GSAP, or CSS')
    e.add_argument('src'); e.add_argument('dst')
    e.add_argument('--format', choices=['gltf', 'usd', 'lottie', 'gsap', 'css'], default=None)
    im = sub.add_parser('import', help='import glTF, USD (.usda; .usdc and .usdz with usd-core), or Lottie JSON into a MotionK spec document')
    im.add_argument('src'); im.add_argument('dst')
    im.add_argument('--format', choices=['gltf', 'usd', 'lottie'], default=None)
    vf = sub.add_parser('verify', help='universal check loop: compare source vs export/spec/bundle per element per frame')
    vf.add_argument('ref')
    vf.add_argument('test', nargs='?', default=None)
    vf.add_argument('--target', choices=['gltf', 'usd', 'lottie', 'spec', 'bundle', 'blender', 'houdini', 'threejs'], default=None)
    vf.add_argument('--tol', type=float, default=1e-3)
    vf.add_argument('--quat-deg-tol', type=float, default=0.3)
    vf.add_argument('--fps', type=float, default=None)
    vf.add_argument('--json', action='store_true', dest='as_json')
    a = ap.parse_args(argv)
    if a.cmd == 'verify':
        import json as _json
        from .verify import verify_target
        tgt = a.target or ('spec' if a.test else 'gltf')
        if tgt == 'bundle':
            if not a.test:
                ap.error('verify --target bundle requires both <ref_bundle> and <test_bundle>')
            report = verify_target('bundle', a.ref, a.test, px_tol=a.tol)
        elif tgt == 'spec':
            if not a.test:
                ap.error('verify --target spec requires both <ref.motionk.json> and <test.motionk.json>')
            report = verify_target('spec', load(a.ref), load(a.test), fps=a.fps, tol=a.tol, quat_deg_tol=a.quat_deg_tol)
        elif tgt in ('gltf', 'usd', 'lottie'):
            report = verify_target(tgt, load(a.ref), tol=a.tol, quat_deg_tol=a.quat_deg_tol)
        else:
            report = verify_target(tgt, a.ref, a.test)
        if a.as_json:
            print(_json.dumps(report, indent=2))
        else:
            st = report['status'].upper()
            if report['status'] == 'skipped':
                print(f'{st} ({tgt}): {report["reason"]}')
            else:
                sm = report['summary']
                print(
                    f'{st} ({tgt}): {sm.get("total_elements", 0)} elements, '
                    f'{sm.get("failed_elements", 0)} failed, '
                    f'max_err={sm.get("max_err", sm.get("rect_err_max_px", 0.0)):.4g}'
                )
        return 1 if report['status'] == 'fail' else 0
    if a.cmd == 'import':
        fmt = a.format or _infer_format(a.src, reading=True)
        if fmt not in ('gltf', 'usd', 'lottie'):
            ap.error(f'Could not infer import format from {a.src!r}; pass --format gltf|usd|lottie')
        from .importers import from_gltf, from_usda, from_lottie
        if fmt == 'gltf':
            doc = from_gltf(a.src)
        elif fmt == 'usd':
            doc = from_usda(a.src)
        else:
            doc = from_lottie(a.src)
        save(doc, a.dst)
        print(f'imported {a.src} -> {a.dst} ({fmt}: {len(doc["entities"])} entities, {len(doc["channels"])} channels)')
        return 0
    if a.cmd == 'export':
        fmt = a.format or _infer_format(a.dst)
        if not fmt:
            ap.error(f'Could not infer export format from {a.dst!r}; pass --format')
        doc = load(a.src)
        if fmt == 'gltf':
            from ..export.gltf import export_gltf
            export_gltf(doc, a.dst)
        elif fmt == 'usd':
            from ..export.usd import export_usd
            export_usd(doc, a.dst)
        elif fmt == 'lottie':
            from ..export.lottie import export_lottie
            export_lottie(doc, a.dst)
        elif fmt in ('gsap', 'css'):
            from .web import to_program
            from ..web.codegen import emit_gsap, emit_css
            prog = to_program(doc)
            code = emit_gsap(prog) if fmt == 'gsap' else emit_css(prog)
            os.makedirs(os.path.dirname(os.path.abspath(a.dst)), exist_ok=True)
            with open(a.dst, 'w', encoding='utf-8') as fh:
                fh.write(code)
        print(f'exported {a.dst} ({fmt})')
        return 0
    if a.cmd == 'convert':
        from .. import motion_io
        from .rigid import from_motion_io
        doc = from_motion_io(motion_io.load(a.src))
        save(doc, a.dst)
        print(f'wrote {a.dst}: {len(doc["entities"])} entities, {len(doc["channels"])} channels')
        a.path = a.dst
    doc = load(a.path)
    errs = validate(doc)
    for e in errs:
        print('ERROR', e)
    fits = check_fit(doc)
    bad = [cid for cid, (_, _, ok) in fits.items() if not ok]
    for cid in bad:
        err, stated, _ = fits[cid]
        print(f'FIT   {cid}: curve is {err:.4g} from its samples, document states {stated:.4g}')
    print('valid' if not errs and not bad else 'INVALID', f'({len(fits)} curves checked)')
    return 1 if errs or bad else 0


if __name__ == '__main__':
    sys.exit(main())
