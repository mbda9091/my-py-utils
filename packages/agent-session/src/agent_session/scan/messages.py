from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from agent_session.history import live_records
from agent_session.models import Issue, Message, natural, obj, timestamp

CONTEXT_SOURCES = {
    "plugin",
    "tool",
    "agent-instructions",
    "session-reference",
    "team-message",
    "goal",
    "skill-invocation",
    "skill-catalog",
    "coordinator",
    "subagent-report",
    "subagent-settled",
    "webhook",
    "agent-message",
    "working-directory",
    "runtime-context",
    "time-context",
    "tool-jobs",
    "schedule",
    "user-approval",
    "fworkflow",
    "fcodex-subagent-input-notice",
}

if TYPE_CHECKING:
    from collections.abc import Generator
    from datetime import datetime

    from agent_session.history import PresetState
    from agent_session.models import Header, Object
    from agent_session.reader import SessionReader


def _codex_role(row: Object, header: Header) -> Literal["user", "assistant"] | None:
    payload = obj(row.get("payload"))
    if row.get("type") == "event_msg":
        kind = payload.get("type")
        roles: dict[str, Literal["user", "assistant"]] = {
            "user_message": "user",
            "agent_message": "assistant",
        }
        if isinstance(kind, str) and kind in roles:
            return roles[kind]
        if kind == "item_completed":
            item = obj(payload.get("item"))
            if item.get("type") == "UserMessage":
                return "user"
            if item.get("type") == "AgentMessage":
                return "assistant"
    # Paginated response_items include model context and mirrors of completed items.
    if (
        row.get("type") == "response_item"
        and header.data.get("history_mode") != "paginated"
        and payload.get("type") == "message"
        and payload.get("role") in ("user", "assistant")
    ):
        return "user" if payload.get("role") == "user" else "assistant"
    return None


def _dsh_role(row: Object, reader: SessionReader, line: int) -> Literal["user", "assistant"] | None:
    kind = row.get("type")
    if kind not in ("user/message", "assistant/message"):
        return None
    operation = row.get("surfaceOp")
    if isinstance(operation, dict) and operation.get("op") == "replace":
        return None
    data = obj(row.get("data"))
    message = data if kind == "user/message" else obj(data.get("message"))
    source = obj(message.get("source")).get("kind")
    if operation == "append" and source == "user" and message.get("role") == "user":
        return "user"
    if operation == "append" and source == "model" and message.get("role") == "assistant":
        return "assistant"
    # Known injected/context sources are deliberately not treated as human dialogue.
    if isinstance(source, str) and source in CONTEXT_SOURCES:
        return None
    reader.errors.append(
        Issue("ambiguous_message_origin", reader.path, "Cannot establish message origin", line)
    )
    return None


Kind = Literal["user", "assistant", "codex_record", "codex_count", "boundary", "compaction"]


@dataclass(frozen=True)
class Event:
    """Short-lived raw record; never stored in candidate batches or report rows."""

    kind: Kind
    stamp: datetime | None
    line: int
    position: int | None
    row: Object


def _codex_kind(row: Object, header: Header, *, usage: bool) -> Kind | None:
    payload = obj(row.get("payload"))
    if usage and row.get("type") == "token_usage_record":
        thread = payload.get("thread_id")
        return "codex_record" if thread is None or thread == header.session_id else None
    if usage and row.get("type") == "event_msg" and payload.get("type") == "token_count":
        if "info" in payload and payload["info"] is None and payload.get("rate_limits"):
            return None
        return "codex_count"
    return _codex_role(row, header)


def _request_kind(row: Object, header: Header) -> Kind | None:
    if header.source == "dsh":
        if row.get("type") in ("compaction/summary", "compaction/end"):
            return "compaction"
        if row.get("type") in ("turn/start", "turn/end", "model/selection"):
            return "boundary"
        if row.get("type") == "user/message" and row.get("surfaceOp") == "append":
            data = obj(row.get("data"))
            if data.get("role") == "user" and obj(data.get("source")).get("kind") in (
                "user",
                "schedule",
            ):
                return "user"
    elif row.get("type") == "turn_context" or (
        row.get("type") == "event_msg"
        and obj(row.get("payload")).get("type")
        in (
            "task_started",
            "task_complete",
            "turn_aborted",
        )
    ):
        return "boundary"
    return None


def events(
    reader: SessionReader, *, usage: bool, requests: bool = False, preset: PresetState | None = None
) -> Generator[Event]:
    header = reader.header
    if header is None:
        msg = "Reader is not open"
        raise RuntimeError(msg)
    dsh = header.source == "dsh"
    for line, row in live_records(reader, header, preset=preset):
        kind = _request_kind(row, header) if requests else None
        if kind is None:
            if usage and dsh and row.get("type") != "assistant/message":
                continue
            kind = _dsh_role(row, reader, line) if dsh else _codex_kind(row, header, usage=usage)
        if kind is None or (usage and not requests and kind == "user"):
            continue
        value = row.get("time" if dsh else "timestamp")
        stamp = timestamp(value, milliseconds=dsh)
        if stamp is None and not (requests and kind in ("user", "boundary", "compaction")):
            code = "missing_message_time" if value is None else "invalid_message_time"
            reader.errors.append(Issue(code, reader.path, "Message has no valid event time", line))
        yield Event(kind, stamp, line, natural(row.get("seq" if dsh else "ordinal")), row)


def location(event: Event, reader: SessionReader) -> Message | None:
    if event.stamp is None:
        return None
    source = "dsh_event_time" if reader.source == "dsh" else "codex_event_timestamp"
    role = "user" if event.kind == "user" else "assistant"
    return Message(role, event.stamp, event.line, event.position, source)


def iter_messages(reader: SessionReader) -> Generator[Message]:
    """Yield message locations and event times, never dialogue text or tool output."""
    for event in events(reader, usage=False):
        if match := location(event, reader):
            yield match
