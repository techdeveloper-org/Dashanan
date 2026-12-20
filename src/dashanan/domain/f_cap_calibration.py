"""Evidence-based f_cap calibration from observed access counts (HLD OAQ-20).

The HLD OAQ-20 starting value (Zone 2 f_cap = 100) is explicitly marked
``[ASSUMED]``: the note says real defaults must be locked from live
access-count telemetry. This module turns an observed access-count sample into
a suggested ``f_cap`` with a stated formula so an operator can apply it via
``PUT /zones/2-episodic/config`` or ``DASHANAN_EPISODIC_F_CAP``.

Formula: ``suggested_f_cap = max(1, ceil(p95(access_counts)))`` -- the
saturation cap at the 95th percentile of observed reads, so the Frequency term
saturates only for the most frequently accessed items. No number is invented:
an empty sample returns ``suggested_f_cap = None``.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from statistics import fmean
from typing import Any


def _percentile(ordered: Sequence[int], fraction: float) -> int:
    """Return the nearest-rank percentile of a sorted non-empty sample."""
    index = min(len(ordered) - 1, max(0, math.ceil(fraction * len(ordered)) - 1))
    return ordered[index]


def calibrate_f_cap(access_counts: Sequence[int]) -> dict[str, Any]:
    """Compute access-count statistics and a suggested f_cap value.

    Args:
        access_counts: One access count per item/episode in the sample.

    Returns:
        dict[str, Any]: Sample size, min/p50/p95/max/mean, the suggested
        f_cap (``max(1, ceil(p95))``) or None when the sample is empty, and
        the method string.
    """
    sample = sorted(int(value) for value in access_counts)
    if not sample:
        return {
            "sample_size": 0,
            "suggested_f_cap": None,
            "method": "p95 of observed access counts (HLD OAQ-20); insufficient telemetry",
        }
    p50 = _percentile(sample, 0.50)
    p95 = _percentile(sample, 0.95)
    return {
        "sample_size": len(sample),
        "min": sample[0],
        "p50": p50,
        "p95": p95,
        "max": sample[-1],
        "mean": fmean(sample),
        "suggested_f_cap": max(1, math.ceil(p95)),
        "method": "p95 of observed access counts (HLD OAQ-20); suggested_f_cap = max(1, ceil(p95))",
    }
