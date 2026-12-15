from __future__ import annotations

from collections import Counter, defaultdict
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

    from agent_session.models import Object, Source

    from .activity import Activity, Bounds, Question
    from .trends import Call


def _status(bounds: Bounds | None) -> str:
    if bounds is None:
        return "incomplete"
    if bounds.interrupted:
        return "interrupted"
    if bounds.outside:
        return "cross_window"
    if bounds.start is None or bounds.end is None or bounds.end < bounds.start:
        return "incomplete"
    return "completed"


def _total(values: Iterable[int | None]) -> int | None:
    total: int | None = None
    for value in values:
        if value is None:
            return None
        total = (total or 0) + value
    return total


def _turn(activity: Activity, turn: str, questions: list[Question], calls: list[Call]) -> Object:
    return {
        "source": activity.source,
        "session_id": activity.session_id,
        "turn_id": turn,
        "origin": questions[0].origin if questions else activity.origin,
        "question_count": sum(q.origin == "human" for q in questions),
        "call_count": len(calls),
        "input_tokens": _total(c.item.usage.input_tokens for c in calls),
        "output_tokens": _total(c.item.tokens for c in calls),
        "total_tokens": _total(c.item.usage.total_tokens for c in calls),
        "status": _status(activity.bounds.get(turn)),
    }


def _averages(turns: list[Object]) -> Object:
    complete = [row for row in turns if row["status"] == "completed"]
    result: Object = {}
    for name in ("call_count", "input_tokens", "output_tokens", "total_tokens"):
        values = [value for row in complete if isinstance(value := row[name], int)]
        result[name] = {
            "mean": sum(values) / len(values) if values else None,
            "turn_count": len(values),
        }
    return result


def efficiency(calls: list[Call], activities: list[Activity]) -> Object:
    """Join only in-window questions and calls, never inferring links from proximity."""
    sessions = {(a.source, a.session_id): a for a in activities}
    prompts: dict[tuple[Source, str, str], list[Question]] = defaultdict(list)
    outputs: dict[tuple[Source, str, str], list[Call]] = defaultdict(list)
    origins: Counter[str] = Counter()
    tools: Counter[bool | None] = Counter()
    unassigned_questions = unassigned_calls = 0
    for activity in activities:
        for question in activity.questions:
            origins[question.origin] += 1
            if question.turn is None:
                unassigned_questions += 1
            else:
                prompts[activity.source, activity.session_id, question.turn].append(question)
    for call in calls:
        session = sessions.get((call.source, call.session_id))
        link = session.links.get((call.item.path, call.item.line)) if session else None
        tools[link.tool if link else None] += 1
        if link is None or link.turn is None:
            unassigned_calls += 1
        else:
            outputs[call.source, call.session_id, link.turn].append(call)

    turns = [
        _turn(sessions[key[0], key[1]], key[2], prompts[key], outputs[key])
        for key in sorted(prompts.keys() | outputs.keys())
    ]
    return {
        "question_count": origins["human"],
        "automatic_count": origins["automatic"],
        "subagent_count": origins["subagent"],
        "turn_count": len(turns),
        "unassigned_call_count": unassigned_calls,
        "unassigned_question_count": unassigned_questions,
        "tool_call_count": tools[True],
        "unknown_tool_count": tools[None],
        "turns": [*turns],
        "averages": _averages(turns),
    }
