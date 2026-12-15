from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest
from agent_session.usage.distribution import distribution

if TYPE_CHECKING:
    from agent_session.models import Object


@pytest.mark.parametrize(
    ("values", "counts"),
    [
        ([], [0] * 6),
        ([0], [1, 0, 0, 0, 0, 0]),
        ([0, 500, 501, 1000, 1001, 2000, 2001, 4000, 4001, 8000, 8001], [2, 2, 2, 2, 2, 1]),
    ],
)
def test_bucket_edges(values: list[int], counts: list[int]) -> None:
    dist = distribution(values)
    buckets = cast("list[Object]", dist["buckets"])
    assert [b["count"] for b in buckets] == counts
    assert [b["share"] for b in buckets] == [c / len(values) if values else None for c in counts]
    assert dist["p99"] == (max(values) if values else None)
    if not values:
        assert all(v is None for k, v in dist.items() if k != "buckets")
