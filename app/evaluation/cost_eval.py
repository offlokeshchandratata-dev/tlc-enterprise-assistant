"""Token and cost accounting across an evaluation run."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel


class CostStats(BaseModel):
    requests: int
    total_tokens: int
    avg_tokens_per_request: float
    avg_input_tokens: float
    avg_output_tokens: float
    total_cost_usd: float | None
    avg_cost_per_request_usd: float | None
    tokens_by_model: dict[str, int]
    note: str | None = None


def cost_stats(usages: Sequence[dict[str, Any]]) -> CostStats:
    n = len(usages)
    total = sum(int(u.get("total_tokens", 0)) for u in usages)
    by_model: dict[str, int] = defaultdict(int)
    for u in usages:
        for c in u.get("calls", []):
            by_model[f"{c['provider']}:{c['model']}"] += int(c["input_tokens"]) + int(
                c["output_tokens"]
            )
    costs = [u.get("cost_usd") for u in usages]
    known = all(c is not None for c in costs)
    total_cost = round(sum(float(c) for c in costs if c is not None), 6) if known else None
    note = None
    if not known:
        note = "cost unknown for some models: set LLM__PRICES for every model in use"
    elif all(k.startswith("offline:") for k in by_model):
        note = "offline model only: tokens are estimates and cost is zero by design"
    return CostStats(
        requests=n,
        total_tokens=total,
        avg_tokens_per_request=round(total / n, 1) if n else 0.0,
        avg_input_tokens=round(sum(int(u.get("input_tokens", 0)) for u in usages) / n, 1)
        if n
        else 0.0,
        avg_output_tokens=round(sum(int(u.get("output_tokens", 0)) for u in usages) / n, 1)
        if n
        else 0.0,
        total_cost_usd=total_cost,
        avg_cost_per_request_usd=round(total_cost / n, 6)
        if (total_cost is not None and n)
        else None,
        tokens_by_model=dict(by_model),
        note=note,
    )
