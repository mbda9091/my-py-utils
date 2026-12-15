from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from agent_session.models import natural, obj, text

if TYPE_CHECKING:
    from datetime import datetime

    from agent_session.filters import Filters
    from agent_session.models import Header, Json, Object, Source
    from agent_session.scan.messages import Event


@dataclass(frozen=True)
class Question:
    stamp: datetime
    turn: str | None
    origin: str = "human"


@dataclass
class Bounds:
    start: datetime | None = None
    end: datetime | None = None
    interrupted: bool = False
    outside: bool = False


@dataclass(frozen=True)
class Link:
    turn: str | None = None
    step: int | None = None
    tool: bool | None = None
    model: str | None = None
    model_source: str | None = None


@dataclass
class Activity:
    source: Source
    session_id: str
    origin: str = "human"
    questions: list[Question] = field(default_factory=list[Question])
    bounds: dict[str, Bounds] = field(default_factory=dict[str, Bounds])
    links: dict[tuple[Path, int], Link] = field(default_factory=dict[tuple[Path, int], Link])
    seen: set[tuple[str, str]] = field(default_factory=set[tuple[str, str]])


def origin(header: Header) -> str:
    data = header.data
    if (
        data.get("delegationDepth")
        or data.get("parent_thread_id")
        or "subagent" in obj(data.get("source"))
    ):
        return "subagent"
    if data.get("origin") in ("schedule", "automation") or data.get("source") in (
        "automation",
        "schedule",
    ):
        return "automatic"
    return "human"


def _id(value: Json) -> str | None:
    return str(value) if natural(value) is not None else text(value)


def _tool(data: Object) -> bool | None:
    parts = obj(data.get("message")).get("content")
    if not isinstance(parts, list) or not parts:
        return None
    types = [obj(part).get("type") for part in parts]
    if "tool-call" in types:
        return True
    return False if all(t in ("reasoning", "text") for t in types) else None


@dataclass
class Tracker:
    """Per-file cursor. Only native boundaries can carry a turn across rows."""

    activity: Activity
    header: Header
    filters: Filters
    current: str | None = None
    selected: str | None = None
    contexts: dict[str, str] = field(default_factory=dict[str, str])
    native: list[tuple[str, Question]] = field(default_factory=list[tuple[str, Question]])
    fallback: list[tuple[str, Question]] = field(default_factory=list[tuple[str, Question]])

    def observe(self, event: Event) -> None:
        dsh = self.header.source == "dsh"
        row = event.row
        data = obj(row.get("data" if dsh else "payload"))
        if row.get("type") == "model/selection":
            self.selected = text(data.get("model"))
            return
        if row.get("type") == "turn_context":
            if context_turn := _id(data.get("turn_id")):
                self.contexts[context_turn] = text(data.get("model")) or ""
            return
        kind = row.get("type") if dsh else data.get("type")
        turn = _id(data.get("turn" if dsh else "turn_id")) or self.current
        if turn is not None:
            bounds = self.activity.bounds.setdefault(turn, Bounds())
            if event.stamp is not None and not self.filters.contains(event.stamp):
                bounds.outside = True
            if event.kind == "boundary":
                self._boundary(kind, turn, bounds, event, data)
        if event.kind == "user":
            self._question(event, data, turn)
        elif event.kind.startswith("codex_") or (dsh and event.kind == "assistant"):
            self.activity.links[self.header.path, event.line] = self._link(data, turn)
            if turn is not None and data.get("interrupted") is True:
                self.activity.bounds[turn].interrupted = True

    def _link(self, data: Object, turn: str | None) -> Link:
        dsh = self.header.source == "dsh"
        source = obj(obj(data.get("message")).get("source")) if dsh else data
        model = text(source.get("model"))
        evidence = "record"
        if not model:
            model = self.selected if dsh else self.contexts.get(turn or "") or None
            evidence = "selection" if dsh else "turn_context"
        return Link(
            turn,
            natural(data.get("step")),
            _tool(data) if dsh else None,
            model,
            evidence if model else None,
        )

    def _boundary(self, kind: Json, turn: str, bounds: Bounds, event: Event, data: Object) -> None:
        if kind in ("task_started", "turn/start"):
            self.current = turn
            bounds.start = event.stamp
        elif kind in ("task_complete", "turn_aborted", "turn/end"):
            if self.current == turn:
                self.current = None
            bounds.end = event.stamp
            bounds.interrupted |= kind == "turn_aborted" or (
                kind == "turn/end" and obj(data.get("reason")).get("kind") != "completed"
            )

    def _question(self, event: Event, data: Object, turn: str | None) -> None:
        if event.stamp is None:
            return
        category = self.activity.origin
        if obj(data.get("source")).get("kind") == "schedule":
            category = "automatic"
        key = text(obj(data.get("item")).get("id")) or text(data.get("id"))
        position = event.position if event.position is not None else event.line
        key = key or f"{turn}:{position}:{event.stamp}"
        target = self.fallback if event.row.get("type") == "response_item" else self.native
        target.append((key, Question(event.stamp, turn, category)))

    def finish(self) -> None:
        native_turns = {question.turn for _, question in self.native}
        self.native.extend(pair for pair in self.fallback if pair[1].turn not in native_turns)
        for key, question in self.native:
            identity = (question.origin, key)
            if identity not in self.activity.seen and self.filters.contains(question.stamp):
                self.activity.seen.add(identity)
                self.activity.questions.append(question)
