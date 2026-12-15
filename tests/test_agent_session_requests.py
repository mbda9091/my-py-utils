from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest
from agent_session.arguments import parse
from agent_session.models import obj
from agent_session.usage.service import report

from tests.test_agent_session import MILLISECONDS, STAMP, codex_message, dsh_message, write_session

if TYPE_CHECKING:
    from pathlib import Path

    from agent_session.models import Object, Source


def _query(root: Path, source: Source, *window: str) -> tuple[Object, list[Object]]:
    option = "--dsh-root" if source == "dsh" else "--codex-home"
    code, data = report(parse(["usage", "--source", source, option, str(root), *window]))
    assert code == 0, data["errors"]
    return obj(data["efficiency"]), cast("list[Object]", data["results"])


def _boundary(seq: int, turn: int, end: str | None = None) -> Object:
    data: Object = {"turn": turn}
    if end:
        data["reason"] = {"kind": end}
    return {
        "seq": seq,
        "type": "turn/end" if end else "turn/start",
        "time": MILLISECONDS + seq,
        "data": data,
    }


def _user(seq: int, source: str = "user") -> Object:
    row = dsh_message(seq, source=source)
    row["time"] = MILLISECONDS + seq
    obj(row["data"])["id"] = f"input-{seq}"
    return row


def _call(seq: int, turn: int, step: int, tokens: int, *, tool: bool = False) -> Object:
    row = dsh_message(seq, source="model", role="assistant")
    row["time"] = MILLISECONDS + seq
    data = obj(row["data"])
    data.update(
        turn=turn,
        step=step,
        usage={"inputTokens": 10, "outputTokens": tokens, "totalTokens": tokens + 10},
    )
    obj(data["message"])["content"] = (
        [{"type": "tool-call"}, {"type": "tool-call"}]
        if tool
        else [{"type": "text", "text": "tool-call"}]
    )
    return row


def test_one_request_three_calls_and_two_tool_outputs(tmp_path: Path) -> None:
    rows = [
        _boundary(0, 1),
        _user(1),
        _call(2, 1, 1, 80, tool=True),
        _call(3, 1, 2, 120, tool=True),
        _call(4, 1, 3, 300),
        _boundary(5, 1, "completed"),
    ]
    write_session(tmp_path, "dsh", rows=rows, compressed=True)
    stats, calls = _query(tmp_path, "dsh")
    assert (
        stats["question_count"],
        stats["turn_count"],
        stats["tool_call_count"],
        stats["unknown_tool_count"],
    ) == (1, 1, 2, 0)
    assert [(row["turn_id"], row["step"], row["tool_call"]) for row in calls] == [
        ("1", 1, True),
        ("1", 2, True),
        ("1", 3, False),
    ]
    (turn,) = cast("list[Object]", stats["turns"])
    assert (
        turn["source"],
        turn["session_id"],
        turn["turn_id"],
        turn["status"],
        turn["question_count"],
    ) == ("dsh", "session-one", "1", "completed", 1)
    for metric, value in (
        ("call_count", 3),
        ("input_tokens", 30),
        ("output_tokens", 500),
        ("total_tokens", 530),
    ):
        assert turn[metric] == value
        assert obj(stats["averages"])[metric] == {"turn_count": 1, "mean": value}


@pytest.mark.parametrize(
    ("source", "depth", "expected"),
    [("user", 0, (1, 0, 0)), ("schedule", 0, (0, 1, 0)), ("user", 1, (0, 0, 1))],
)
def test_unanswered_input_origin_and_deduplication(
    tmp_path: Path, source: str, depth: int, expected: tuple[int, int, int]
) -> None:
    user = _user(3, source)
    write_session(
        tmp_path,
        "dsh",
        header_values={"seedLength": 1, "delegationDepth": depth},
        rows=[
            _user(0),
            _boundary(1, 1),
            _user(2, "plugin"),
            user,
            {**user, "seq": 4},
        ],
    )
    stats, calls = _query(tmp_path, "dsh", "--since", STAMP)
    assert not calls
    assert (stats["question_count"], stats["automatic_count"], stats["subagent_count"]) == expected
    assert obj(stats["averages"])["call_count"] == {"turn_count": 0, "mean": None}


def test_turns_crossing_window_and_interruption_not_averaged(tmp_path: Path) -> None:
    write_session(
        tmp_path,
        "dsh",
        rows=[
            _boundary(0, 1),
            _user(1),
            _call(2, 1, 1, 5),
            _boundary(3, 1, "completed"),
            _boundary(4, 2),
            _user(5),
            _call(6, 2, 1, 8),
            _boundary(7, 2, "aborted"),
            _boundary(8, 3),
            _user(9),
            _call(10, 3, 1, 20),
            _boundary(11, 3, "completed"),
        ],
    )
    cutoff = "2026-11-19T08:00:00.002Z"
    before, early_calls = _query(tmp_path, "dsh", "--until", cutoff)
    assert before["question_count"] == 1
    assert not early_calls
    stats, calls = _query(tmp_path, "dsh", "--since", cutoff)
    assert [r["output_tokens"] for r in calls] == [5, 8, 20]
    assert (stats["question_count"], stats["turn_count"]) == (2, 3)
    turns = cast("list[Object]", stats["turns"])
    assert {str(t["turn_id"]): t["status"] for t in turns} == {
        "1": "cross_window",
        "2": "interrupted",
        "3": "completed",
    }
    assert obj(stats["averages"])["output_tokens"] == {"mean": 20, "turn_count": 1}


def _event(kind: str) -> Object:
    payload: Object = {"type": kind, "turn_id": "t"}
    if kind == "item_completed":
        payload["item"] = {"type": "UserMessage", "id": "u"}
    return {"type": "event_msg", "timestamp": STAMP, "payload": payload}


def _record(response: str, turn: str | None) -> Object:
    payload: Object = {"response_id": response, "usage": {"output_tokens": 7}}
    if turn:
        payload["turn_id"] = turn
    return {"type": "token_usage_record", "timestamp": STAMP, "payload": payload}


def test_codex_unanswered_input_only_matches_window_once(tmp_path: Path) -> None:
    question = _event("item_completed")
    write_session(
        tmp_path,
        header_values={"history_mode": "paginated"},
        rows=[
            _event("task_started"),
            question,
            question,
            codex_message(),
            {**_event("user_message"), "replayed": True},
        ],
    )
    stats, calls = _query(tmp_path, "codex", "--since", STAMP)
    assert not calls
    assert stats["question_count"] == 1
    earlier, _ = _query(tmp_path, "codex", "--until", STAMP)
    assert earlier["question_count"] == 0


def test_codex_incomplete_and_unassigned_are_not_inferred(tmp_path: Path) -> None:
    write_session(
        tmp_path,
        rows=[
            _event("task_started"),
            _event("item_completed"),
            _record("a", "t"),
            _event("task_complete"),
            _record("b", "no-boundary"),
            _record("c", None),
            {
                "type": "event_msg",
                "timestamp": STAMP,
                "payload": {"type": "user_message", "message": "input"},
            },
        ],
    )
    stats, calls = _query(tmp_path, "codex")
    assert (stats["unassigned_call_count"], stats["unassigned_question_count"]) == (1, 1)
    assert [r["turn_id"] for r in calls] == ["t", "no-boundary", None]
    assert all(r["tool_call"] is None for r in calls)
    assert stats["unknown_tool_count"] == len(calls)
    turns = cast("list[Object]", stats["turns"])
    assert {str(t["turn_id"]): t["status"] for t in turns} == {
        "t": "completed",
        "no-boundary": "incomplete",
    }
    averages = obj(stats["averages"])
    assert averages["call_count"] == {"mean": 1, "turn_count": 1}
    assert averages["output_tokens"] == {"mean": 7, "turn_count": 1}
    assert averages["input_tokens"] == {"mean": None, "turn_count": 0}
    assert averages["total_tokens"] == {"mean": None, "turn_count": 0}
