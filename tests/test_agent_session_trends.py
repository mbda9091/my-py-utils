from __future__ import annotations

import time
from typing import TYPE_CHECKING, cast

from agent_session.arguments import parse
from agent_session.models import obj
from agent_session.usage.service import report

from tests.test_agent_session import STAMP, dsh_message, write_session

if TYPE_CHECKING:
    from pathlib import Path

    import pytest
    from agent_session.models import Object

FIELDS = (
    "input_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "reasoning_tokens",
    "total_tokens",
)


def _primary(stamp: str, usage: Object) -> Object:
    return {
        "type": "token_usage_record",
        "timestamp": stamp,
        "payload": {"response_id": stamp, "usage": usage},
    }


def _metric(known: int, unknown: int, total: int | None) -> Object:
    return {"known_count": known, "unknown_count": unknown, "known_sum": total}


def _check(group: Object, calls: int, sessions: int, inputs: int) -> None:
    assert (group["call_count"], group["session_count"]) == (calls, sessions)
    metrics = obj(group["metrics"])
    assert set(metrics) == set(FIELDS)
    assert metrics["input_tokens"] == _metric(calls, 0, inputs)


def test_cross_platform_trends(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    usage: Object = {
        "input_tokens": 30,
        "cached_input_tokens": 9,
        "cache_write_input_tokens": 2,
        "reasoning_output_tokens": 1,
        "total_tokens": 34,
        "output_tokens": 4,
    }
    write_session(
        tmp_path,
        header_values={"cwd": "/repo/sub/.."},
        rows=[
            _primary(STAMP, usage),
            _primary("2026-11-19T16:00:00Z", {"input_tokens": 12, "output_tokens": 6}),
        ],
    )
    model = dsh_message(source="model", role="assistant")
    obj(model["data"])["usage"] = {
        "inputTokens": 20,
        "cacheReadTokens": 0,
        "cacheWriteTokens": 3,
        "reasoningTokens": 2,
        "totalTokens": 25,
        "outputTokens": 5,
    }
    write_session(tmp_path, "dsh", header_values={"cwd": None}, rows=[model])
    try:
        with monkeypatch.context() as env:
            env.setenv("TZ", "UTC-8")
            time.tzset()
            code, data = report(
                parse(["usage", "--codex-home", str(tmp_path), "--dsh-root", str(tmp_path)])
            )
    finally:
        time.tzset()
    assert code == 0
    summary = obj(data["summary"])
    assert summary["complete"] is True
    median_output = 5
    assert obj(summary["output_distribution"])["p50"] == median_output
    _check(summary, 3, 2, 62)
    rows = cast("list[Object]", data["results"])
    assert [[r[k] for k in FIELDS] for r in rows] == [
        [30, 9, 2, 1, 34],
        [20, 0, 3, 2, 25],
        [12, None, None, None, None],
    ]
    assert [(r["cwd"], r["local_date"], r["utc_offset"]) for r in rows] == [
        ("/repo", "2026-11-19", "+08:00"),
        (None, "2026-11-19", "+08:00"),
        ("/repo", "2026-11-20", "+08:00"),
    ]
    assert [obj(summary["metrics"])[k] for k in FIELDS[1:]] == [
        _metric(2, 1, n) for n in (9, 5, 3, 59)
    ]
    for key in ("sessions", "sources", "projects"):
        label = "cwd" if key == "projects" else "source"
        groups = sorted(cast("list[Object]", data[key]), key=lambda r: str(r[label]))
        assert [g[label] for g in groups] == (
            ["/repo", None] if key == "projects" else ["codex", "dsh"]
        )
        first, second = groups
        _check(first, 2, 1, 42)
        _check(second, 1, 1, 20)
    days = sorted(cast("list[Object]", data["dates"]), key=lambda d: str(d["local_date"]))
    assert [(d["local_date"], d["utc_offsets"]) for d in days] == [
        ("2026-11-19", ["+08:00"]),
        ("2026-11-20", ["+08:00"]),
    ]
    _check(days[0], 2, 2, 50)
    _check(days[1], 1, 1, 12)
    assert obj(days[1]["metrics"])["total_tokens"] == _metric(0, 1, None)


def test_legacy_trends_use_last_not_cumulative(tmp_path: Path) -> None:
    info: Object = {
        "last_token_usage": {"input_tokens": 8, "output_tokens": 4, "cached_input_tokens": 0},
        "total_token_usage": {"input_tokens": 100, "output_tokens": 4, "total_tokens": 104},
    }
    write_session(
        tmp_path,
        rows=[
            {
                "type": "event_msg",
                "timestamp": STAMP,
                "payload": {"type": "token_count", "info": info},
            }
        ],
    )
    code, data = report(parse(["usage", "--source", "codex", "--codex-home", str(tmp_path)]))
    assert code == 0
    summary = obj(data["summary"])
    _check(summary, 1, 1, 8)
    metrics = obj(summary["metrics"])
    assert metrics["cache_read_tokens"] == _metric(1, 0, 0)
    assert metrics["total_tokens"] == _metric(0, 1, None)
