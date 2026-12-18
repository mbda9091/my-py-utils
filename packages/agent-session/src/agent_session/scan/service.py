from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from agent_session.models import Issue, ScanError
from agent_session.reader import SessionReader

from .messages import events, iter_messages, location

if TYPE_CHECKING:
    from collections.abc import Generator
    from datetime import datetime

    from agent_session.filters import Filters
    from agent_session.models import Discovery, Message, Object, SessionFile

    from .messages import Kind

Strategy = Literal["dialogue", "usage_evidence", "requests"]
State = Literal["hit", "miss", "unfiltered", "indeterminate"]


@dataclass
class Decision:
    session: SessionFile
    state: State = "unfiltered"
    match: Message | None = None
    kind: Kind | None = None
    errors: list[Issue] = field(default_factory=list[Issue])
    started: bool = False
    compaction: bool = False


@dataclass
class Batch:
    items: list[Decision]
    summary: dict[str, int]
    errors: list[Issue]
    discovery: Discovery

    def candidates(self) -> list[SessionFile]:
        """Include all eligible versions of each potential match, but no unrelated misses."""
        groups = {
            (d.session.header.source, d.session.header.session_id)
            for d in self.items
            if d.state != "miss"
        }
        return [
            d.session
            for d in self.items
            if (d.session.header.source, d.session.header.session_id) in groups
        ]


@contextmanager
def open_session(session: SessionFile) -> Generator[SessionReader, None, None]:
    header = session.header
    with SessionReader(header.path, header.source, snapshot=session.snapshot) as reader:
        if reader.header != header:
            raise ScanError(Issue("source_changed", header.path, "Header changed after discovery"))
        yield reader


def _probe(session: SessionFile, filters: Filters, strategy: Strategy) -> Decision:
    result = Decision(session, "indeterminate")
    try:
        with open_session(session) as reader:
            result.started = True
            if strategy == "dialogue":
                with closing(iter_messages(reader)) as messages:
                    result.match = next(
                        (m for m in messages if filters.contains(m.timestamp)), None
                    )
                if result.match:
                    result.kind = result.match.role
            else:
                with closing(
                    events(reader, usage=True, requests=strategy == "requests")
                ) as records:
                    for event in records:
                        if event.kind == "compaction":
                            result.compaction |= event.stamp is None or filters.contains(
                                event.stamp
                            )
                            continue
                        if (
                            event.kind != "boundary"
                            and event.stamp is not None
                            and filters.contains(event.stamp)
                        ):
                            result.match = location(event, reader)
                            result.kind = event.kind
                            break
            result.errors.extend(reader.errors)
            if result.match:
                result.state = "hit"
            elif reader.complete and not result.errors:
                result.state = "miss"
    except ScanError as error:
        result.errors.append(error.issue)
    except OSError:
        result.errors.append(
            Issue("file_read_error", session.header.path, "Cannot scan message times")
        )
    return result


def scan(found: Discovery, filters: Filters, strategy: Strategy = "dialogue") -> Batch:
    items: list[Decision] = []
    errors = list(found.errors)
    summary = {
        "candidate_files": found.candidates,
        "valid_files": len(found.files),
        "matched_files": 0,
        "directory_excluded_files": 0,
        "unknown_cwd_excluded_files": 0,
        "time_excluded_files": 0,
        "indeterminate_time_files": 0,
        "header_only_files": len(found.files),
        "body_scanned_files": 0,
        "early_stopped_files": 0,
        "error_count": 0,
    }
    for session in found.files:
        reason = filters.directory_reason(session.cwd)
        if reason is not None:
            summary[reason] += 1
            continue
        item = _probe(session, filters, strategy) if filters.timed else Decision(session)
        items.append(item)
        errors.extend(item.errors)
        summary["body_scanned_files"] += int(item.started)
        summary["header_only_files"] -= int(item.started)
        summary["indeterminate_time_files"] += int(bool(item.errors))
        summary["time_excluded_files"] += int(item.state == "miss")
        summary["early_stopped_files"] += int(item.state == "hit")
        summary["matched_files"] += int(item.state in ("hit", "unfiltered"))
    summary["error_count"] = len(errors)
    return Batch(items, summary, errors, found)


def _match_json(message: Message, *, partial: bool, source: str) -> Object:
    result: Object = {
        "timestamp": message.timestamp.isoformat(),
        "time_source": message.time_source,
        "line_number": message.line_number,
        "scan_state": "first_match_with_errors" if partial else "first_match",
    }
    if message.position is not None:
        result["ordinal" if source == "codex" else "seq"] = message.position
    return result


def select_files(
    found: Discovery, filters: Filters
) -> tuple[list[Object], dict[str, int], list[Issue]]:
    batch = scan(found, filters)
    selected: list[tuple[datetime, str, str, Object]] = []
    for item in batch.items:
        if item.state not in ("hit", "unfiltered"):
            continue
        session = item.session
        row = session.as_json()
        sort_time = session.updated_at
        if item.match:
            row["match"] = _match_json(
                item.match, partial=bool(item.errors), source=session.header.source
            )
            sort_time = item.match.timestamp
        selected.append((sort_time, session.header.source, str(session.header.path), row))
    selected.sort(key=lambda item: (-item[0].timestamp(), item[1], item[2]))
    return [item[3] for item in selected], batch.summary, batch.errors
