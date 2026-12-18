from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from agent_session.models import natural, obj, text

from .distribution import rank_statistics

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_session.models import Json, Object

    from .compactions import Compactions
    from .trends import Call


_USAGE_FIELDS = (
    "effective_input_tokens",
    "input_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "output_tokens",
    "reasoning_tokens",
    "total_tokens",
)


def _coverage(values: Sequence[float], count: int) -> Object:
    return {
        "known_count": len(values),
        "unknown_count": count - len(values),
        "known_sum": sum(values) if values else None,
    }


def _stats(values: Sequence[float], count: int) -> Object:
    return {**_coverage(values, count), **rank_statistics(sorted(values))}


def _values(items: list[Object], field: str) -> list[int]:
    return [v for item in items if (v := natural(item.get(field))) is not None]


def _counts(rows: list[Object]) -> Object:
    return {
        "summary_count": sum(row["has_summary"] is True for row in rows),
        "normal_end_count": sum(row["end_status"] == "normal" for row in rows),
        "failed_end_count": sum(row["end_status"] == "failed" for row in rows),
        "unknown_end_count": sum(row["end_status"] == "unknown" for row in rows),
    }


def _summary(rows: list[Object]) -> Object:
    summaries = [row for row in rows if row["has_summary"]]
    usage = [obj(row["request_usage"]) for row in summaries]
    return {
        "record_count": len(rows),
        **_counts(rows),
        "session_count": len({text(row["session_id"]) for row in rows}),
        "shadowed_tokens": _stats(_values(summaries, "shadowed_tokens"), len(summaries)),
        "request_usage": {
            field: _stats(_values(usage, field), len(usage)) for field in _USAGE_FIELDS
        },
    }


def _budget(rows: list[Object]) -> Object:
    usage = [obj(row["request_usage"]) for row in rows]
    ratios: list[float] = []
    over_cap = 0
    for row in rows:
        ratio = obj(row["tuning"]).get("output_budget_utilization")
        if not isinstance(ratio, (int, float)) or isinstance(ratio, bool):
            continue
        if ratio > 1:
            over_cap += 1
        elif ratio >= 0:
            ratios.append(ratio)
    return {
        **_counts(rows),
        "over_cap_count": over_cap,
        "output_budget_utilization": _stats(ratios, len(rows)),
        "effective_input_tokens": _stats(_values(usage, "effective_input_tokens"), len(rows)),
        "output_tokens": _stats(_values(usage, "output_tokens"), len(rows)),
        "total_tokens": _stats(_values(usage, "total_tokens"), len(rows)),
    }


def _groups(rows: list[Object], *, include_models: bool = True) -> tuple[list[Json], list[Json]]:
    groups: dict[tuple[str | None, str | None], list[Object]] = defaultdict(list)
    for row in rows:
        groups[text(row["provider"]), text(row["model"])].append(row)
    models: list[Json] = []
    budgets: list[Json] = []
    for provider, model in sorted(groups, key=lambda k: (None in k, k[0] or "", k[1] or "")):
        group = groups[provider, model]
        route: Object = {"provider": provider, "model": model}
        if include_models:
            models.append({**route, **_summary(group)})
        caps: dict[int | None, list[Object]] = defaultdict(list)
        for row in group:
            if row["has_summary"]:
                caps[natural(obj(row["tuning"]).get("summary_max_tokens"))].append(row)
        budgets.extend(
            {**route, "summary_max_tokens": cap, **_budget(caps[cap])}
            for cap in sorted(caps, key=lambda c: (c is None, c or 0))
        )
    return models, budgets


def _interval_stats(tuning: list[Object], pairs: int) -> Object:
    return {
        field: _stats(_values(tuning, field), pairs)
        for field in ("requests_between_compactions", "interval_ms")
    }


def _intervals(rows: list[Object]) -> Object:
    summaries = [row for row in rows if row["has_summary"]]
    # Each session's first summary is not an unknown interval: there is no pair.
    pairs = len(summaries) - len({text(row["session_id"]) for row in summaries})
    tuning = [obj(row["tuning"]) for row in summaries]
    return _interval_stats(tuning, pairs)


def _presets(rows: list[Object], intervals: dict[str, list[Object]]) -> list[Json]:
    groups: dict[str | None, list[Object]] = defaultdict(list)
    for row in rows:
        groups[text(row["agent_preset"])].append(row)
    result: list[Json] = []
    for preset in sorted(groups, key=lambda p: (p is None, p or "")):
        group = groups[preset]
        pairs = intervals.get(preset or "", [])
        _, budgets = _groups(group, include_models=False)
        result.append(
            {
                "agent_preset": preset,
                **_summary(group),
                "tuning": {"budgets": budgets, "intervals": _interval_stats(pairs, len(pairs))},
            }
        )
    return result


def _overhead(rows: list[Object], calls: list[Call], *, valid: bool) -> Object:
    # End-only records deliberately contribute unknown costs unlike summary-only metrics.
    costs = _values([obj(row["request_usage"]) for row in rows], "total_tokens")
    ordinary = [v for call in calls if (v := call.item.usage.total_tokens) is not None]
    compaction = sum(costs)
    total = compaction + sum(ordinary)
    known = valid and len(costs) == len(rows) and len(ordinary) == len(calls)
    return {
        "compaction": _coverage(costs, len(rows)),
        "ordinary": _coverage(ordinary, len(calls)),
        "compaction_token_cost_ratio": compaction / total if known and total else None,
    }


def report(data: Compactions, calls: list[Call]) -> Object:
    rows = data.rows
    sessions: dict[str, list[Object]] = defaultdict(list)
    for row in rows:
        sessions[str(row["session_id"])].append(row)
    models, budgets = _groups(rows)
    return {
        "source": "dsh",
        "complete": data.complete,
        "summary": _summary(rows),
        "models": models,
        "presets": _presets(rows, data.preset_intervals),
        "sessions": [
            {"session_id": key, "record_count": len(group), **_counts(group)}
            for key, group in sorted(sessions.items())
        ],
        "results": [*rows],
        "tuning": {
            "budgets": budgets,
            "intervals": _intervals(rows),
            "overhead": _overhead(rows, calls, valid=data.complete and not data.invalid_total),
        },
        "diagnostics": data.diagnostics,
    }
