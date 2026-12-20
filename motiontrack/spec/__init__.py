"""MotionK motion spec v1: one format for every kind of motion (docs/MOTION_SPEC.md).

    from motiontrack import spec
    doc = spec.load('shot.motionk.json')
    problems = spec.validate(doc)            # [] when valid
    fits = spec.check_fit(doc)               # every curve against its measured samples
"""
from .io import SPEC_VERSION, SCHEMA_PATH, new_doc, save, load, validate, check_fit, arr
from .curves import ease, eval_keys, cubic_bezier, spring, steps, points, NotEvaluable

__all__ = ['SPEC_VERSION', 'SCHEMA_PATH', 'new_doc', 'save', 'load', 'validate', 'check_fit', 'arr',
           'ease', 'eval_keys', 'cubic_bezier', 'spring', 'steps', 'points', 'NotEvaluable']
