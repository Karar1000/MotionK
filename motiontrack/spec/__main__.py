"""Command line: convert to, check and inspect MotionK spec documents.

    python -m motiontrack.spec convert out/b3_motion.json out/b3.motionk.json   # solver output -> spec
    python -m motiontrack.spec check out/b3.motionk.json                        # schema + rules + curve fits
"""
import argparse
import sys

from . import load, save, validate, check_fit


def main(argv=None):
    ap = argparse.ArgumentParser(prog='python -m motiontrack.spec')
    sub = ap.add_subparsers(dest='cmd', required=True)
    c = sub.add_parser('convert', help='motiontrack/1 solver output -> MotionK spec')
    c.add_argument('src'); c.add_argument('dst')
    k = sub.add_parser('check', help='validate a spec document and measure every curve against its samples')
    k.add_argument('path')
    a = ap.parse_args(argv)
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
