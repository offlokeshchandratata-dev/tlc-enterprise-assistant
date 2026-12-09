"""Latency percentiles (nearest-rank method, no interpolation surprises)."""

from __future__ import annotations

import math
from collections.abc import Sequence

from pydantic import BaseModel


class LatencyStats(BaseModel):
    count: int
    p50_ms: float
    p95_ms: float
    p99_ms: float
    mean_ms: float
    max_ms: float


def percentile(values: Sequence[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return float(ordered[rank - 1])


def latency_stats(values_ms: Sequence[float]) -> LatencyStats:
    return LatencyStats(
        count=len(values_ms),
        p50_ms=round(percentile(values_ms, 50), 2),
        p95_ms=round(percentile(values_ms, 95), 2),
        p99_ms=round(percentile(values_ms, 99), 2),
        mean_ms=round(sum(values_ms) / len(values_ms), 2) if values_ms else 0.0,
        max_ms=round(max(values_ms), 2) if values_ms else 0.0,
    )
