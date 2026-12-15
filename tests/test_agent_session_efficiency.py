from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, cast

from agent_session.models import obj
from agent_session.usage.activity import Activity, Bounds, Link, Question
from agent_session.usage.common import Detail, Usage
from agent_session.usage.efficiency import efficiency
from agent_session.usage.trends import Call

if TYPE_CHECKING:
    from agent_session.models import Object

START = datetime(2026, 11, 19, tzinfo=UTC)
END = START + timedelta(minutes=2)
PATH = Path("private-session-file")


def _call(line: int, tokens: int | None, usage: Usage | None = None) -> Call:
    item = Detail(PATH, line, START, "dsh_message", tokens, usage=usage or Usage())
    return Call.create("dsh", "one", item, None)


def test_one_question_three_model_calls() -> None:
    activity = Activity("dsh", "one")
    activity.questions.append(Question(START, "t"))
    activity.bounds["t"] = Bounds(START, END)
    amounts = (80, 120, 300)
    calls: list[Call] = []
    for step, tokens in enumerate(amounts):
        line = step + 2
        activity.links[PATH, line] = Link("t", step, step < len(amounts) - 1)
        calls.append(_call(line, tokens, Usage(input_tokens=10, total_tokens=tokens + 10)))
    report = efficiency(calls, [activity])
    assert report["question_count"] == report["turn_count"] == 1
    assert report["tool_call_count"] == len(amounts) - 1
    assert report["unknown_tool_count"] == 0
    assert report["turns"] == [
        {
            "source": "dsh",
            "session_id": "one",
            "turn_id": "t",
            "origin": "human",
            "question_count": 1,
            "call_count": 3,
            "status": "completed",
            "input_tokens": 30,
            "output_tokens": 500,
            "total_tokens": 530,
        }
    ]


def test_prompt_only_and_nonhuman_origins_keep_sessions_separate() -> None:
    parent = Activity("dsh", "one")
    parent.questions.extend([Question(START, "t"), Question(START, None)])
    parent.bounds["other"] = Bounds(START, END)
    automatic = Activity("codex", "one", "automatic")
    automatic.questions.append(Question(START, "t", "automatic"))
    child = Activity("dsh", "two", "subagent")
    child.questions.append(Question(START, "t", "subagent"))
    report = efficiency([], [parent, child, automatic])
    assert report["question_count"] == len(parent.questions)
    assert report["unassigned_question_count"] == 1
    assert report["automatic_count"] == report["subagent_count"] == 1
    turns = cast("list[Object]", report["turns"])
    assert [t["origin"] for t in turns] == ["automatic", "human", "subagent"]
    assert all(t["status"] == "incomplete" and t["call_count"] == 0 for t in turns)
    assert obj(report["averages"])["call_count"] == {"mean": None, "turn_count": 0}


def test_only_complete_turns_with_known_metric_contribute_to_mean() -> None:
    activity = Activity("dsh", "one")
    activity.bounds.update(
        a=Bounds(START, END),
        b=Bounds(START, END),
        c=Bounds(START, END, interrupted=True),
        d=Bounds(START, END, outside=True),
        e=Bounds(start=START),
    )
    for line, turn in enumerate("aabcde", start=2):
        activity.links[PATH, line] = Link(turn)
    calls = [
        _call(2, 1, Usage(input_tokens=10)),
        _call(3, 3),
        _call(4, 0, Usage(input_tokens=0)),
        _call(5, 100),
        _call(6, 100),
        _call(7, None),
        _call(8, 100),
    ]
    report = efficiency(calls, [activity])
    assert report["unassigned_call_count"] == 1
    assert report["unknown_tool_count"] == len(calls)
    turns = cast("list[Object]", report["turns"])
    assert [t["status"] for t in turns] == [
        "completed",
        "completed",
        "interrupted",
        "cross_window",
        "incomplete",
    ]
    assert turns[0]["input_tokens"] is None
    assert turns[-1]["output_tokens"] is None
    assert report["averages"] == {
        "call_count": {"mean": 1.5, "turn_count": 2},
        "input_tokens": {"mean": 0, "turn_count": 1},
        "output_tokens": {"mean": 2, "turn_count": 2},
        "total_tokens": {"mean": None, "turn_count": 0},
    }
