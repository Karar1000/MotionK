"""Consensus of two independent point trackers that followed the same query points.

Per point and frame:
  both see it and agree within tol px -> mean position, confidence = min of the two (boosted)
  both see it and disagree            -> dropped (one of them slipped)
  only one sees it                    -> kept at reduced confidence (soft), or dropped (strict)
"""
import numpy as np


def consensus(A, cA, B, cB, tol=1.5, single_weight=0.3, strict=False):
    fa, fb = np.isfinite(A[..., 0]), np.isfinite(B[..., 0])
    d = np.linalg.norm(np.nan_to_num(A) - np.nan_to_num(B), axis=-1)
    agree = fa & fb & (d < tol)
    out = np.full(A.shape, np.nan, np.float32)
    conf = np.zeros(A.shape[:2], np.float32)
    out[agree] = 0.5 * (A[agree] + B[agree])
    conf[agree] = np.minimum(1.0, 0.5 * (cA[agree] + cB[agree]) + 0.2)
    if not strict:
        oa = fa & ~fb
        ob = fb & ~fa
        out[oa] = A[oa]; conf[oa] = single_weight * cA[oa]
        out[ob] = B[ob]; conf[ob] = single_weight * cB[ob]
    stats = dict(both=int((fa & fb).sum()), agree=int(agree.sum()),
                 disagree=int((fa & fb & ~agree).sum()), only_a=int((fa & ~fb).sum()), only_b=int((fb & ~fa).sum()))
    return out, conf, stats
