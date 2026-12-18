from __future__ import annotations

from bisect import bisect_right
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_session.models import Json, Object


def rank_statistics(ordered: Sequence[float]) -> Object:
    n = len(ordered)
    result: Object = {
        "min": ordered[0] if n else None,
        "max": ordered[-1] if n else None,
        "mean": sum(ordered) / n if n else None,
    }
    for percentile in (50, 90, 95, 99):
        result[f"p{percentile}"] = ordered[(percentile * n - 1) // 100] if n else None
    return result


def distribution(values: list[int]) -> Object:
    ordered = sorted(values)
    n = len(ordered)
    result = rank_statistics(ordered)
    buckets: list[Json] = []
    lower = start = 0
    for upper in (500, 1000, 2000, 4000, 8000, None):
        end = bisect_right(ordered, upper, lo=start) if upper is not None else n
        count = end - start
        buckets.append(
            {"lower": lower, "upper": upper, "count": count, "share": count / n if n else None}
        )
        if upper is not None:
            lower, start = upper + 1, end
    result["buckets"] = buckets
    return result
