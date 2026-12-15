from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest
from agent_session.arguments import parse
from agent_session.models import obj
from agent_session.usage.service import report

from tests.test_agent_session import MILLISECONDS, STAMP, dsh_message, write_session

if TYPE_CHECKING:
    from pathlib import Path

    from agent_session.models import Object


def _record(key: str, inputs: int, cached: int | None, model: str | None = None) -> Object:
    return {
        "type": "token_usage_record",
        "timestamp": STAMP,
        "payload": {
            "turn_id": "first",
            "response_id": key,
            "model": model,
            "usage": {
                "input_tokens": inputs,
                "cached_input_tokens": cached,
                "output_tokens": 3,
                "reasoning_output_tokens": 2,
            },
        },
    }


def _context(turn: str, model: str) -> Object:
    return {
        "type": "turn_context",
        "timestamp": STAMP,
        "payload": {"turn_id": turn, "model": model},
    }


def test_context_not_retroactive_and_weighted_cache(tmp_path: Path) -> None:
    write_session(
        tmp_path,
        rows=[
            _context("other", "wrong"),
            _record("1", 0, 0),
            _context("first", "A"),
            _record("2", 100, 20),
            _record("3", 10, 10),
            _record("4", 100, None),
            _record("5", 10, 12),
            _record("6", 0, 0, "B"),
            _context("first", "C"),
            _record("7", 20, 0),
        ],
    )
    code, data = report(parse(["usage", "--source", "codex", "--codex-home", str(tmp_path)]))
    assert code == 0
    calls = cast("list[Object]", data["results"])
    assert [r["model"] for r in calls] == [None, "A", "A", "A", "A", "B", "C"]
    assert calls[5]["model_source"] == "record"
    assert calls[1]["model_source"] == "turn_context"
    assert data["model_coverage"] == {"known_count": 6, "unknown_count": 1, "share": 6 / 7}
    unknown, a, b, c = cast("list[Object]", data["models"])
    assert unknown["model"] is None
    assert unknown["cache_hit_rate"] is b["cache_hit_rate"] is None
    assert (a["cache_sample_count"], a["cache_hit_rate"]) == (2, pytest.approx(30 / 110))
    assert c["cache_hit_rate"] == 0
    assert obj(obj(a["metrics"])["reasoning_tokens"])["known_sum"] == len(calls[1:5]) * 2
    assert (
        sum(int(str(r["known_output_tokens"])) for r in (unknown, a, b, c))
        == obj(data["summary"])["known_output_tokens"]
    )


def _selection(model: str | None) -> Object:
    return {"type": "model/selection", "time": MILLISECONDS - 1, "data": {"model": model}}


def _model(seq: int, model: str | None) -> Object:
    row = dsh_message(seq, source="model", role="assistant")
    data = obj(row["data"])
    obj(obj(data["message"])["source"])["model"] = model
    data["usage"] = {"outputTokens": 2, "inputTokens": 50, "cacheReadTokens": 20}
    return row


def test_dsh_selection_is_bounded_and_not_comparable(tmp_path: Path) -> None:
    write_session(
        tmp_path,
        "dsh",
        rows=[_selection("A"), _model(1, None), _model(2, "B"), _selection(None), _model(3, None)],
    )
    write_session(tmp_path, rows=[_record("one", 100, 20, "A")])
    code, data = report(
        parse(
            ["usage", "--codex-home", str(tmp_path), "--dsh-root", str(tmp_path), "--since", STAMP]
        )
    )
    assert code == 0
    calls = cast("list[Object]", data["results"])
    assert [(c["model"], c["model_source"]) for c in calls] == [
        ("A", "record"),
        ("A", "selection"),
        ("B", "record"),
        (None, None),
    ]
    groups = cast("list[Object]", data["models"])
    assert [(g["source"], g["model"]) for g in groups] == [
        ("codex", "A"),
        ("dsh", None),
        ("dsh", "A"),
        ("dsh", "B"),
    ]
    assert all(g["cache_hit_rate"] is None for g in groups[1:])
    assert all(g["cache_sample_count"] == 0 for g in groups[1:])


def test_no_calls_no_model_share(tmp_path: Path) -> None:
    _, data = report(parse(["usage", "--source", "dsh", "--dsh-root", str(tmp_path)]))
    assert data["models"] == []
    assert obj(data["model_coverage"])["share"] is None
