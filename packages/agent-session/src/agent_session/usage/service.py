from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_session.discovery import discover
from agent_session.models import Issue
from agent_session.scan.service import scan

from . import codex, dsh
from .common import Detail, Group, Stream
from .distribution import distribution

if TYPE_CHECKING:
    from pathlib import Path

    from agent_session.arguments import Query
    from agent_session.models import Json, Object, Source
    from agent_session.scan.service import Batch


@dataclass
class Totals:
    calls: list[Detail] = field(default_factory=list[Detail])
    complete: bool = True

    def include(self, other: Totals) -> None:
        self.calls.extend(other.calls)
        self.complete &= other.complete

    def as_json(self) -> Object:
        known = [d.tokens for d in self.calls if d.tokens is not None]
        return {
            "known_count": len(known),
            "unknown_count": len(self.calls) - len(known),
            "known_output_tokens": sum(known),
            "output_distribution": distribution(known),
            "complete": self.complete,
        }


def _diagnostics(issues: list[Issue]) -> list[Json]:
    # Discovery and both passes can encounter the same bad line.
    unique = {(i.source or "codex", str(i.path), i.line_number or 0, i.code) for i in issues}
    return [
        {"source": source, "path": path, "line_number": line or None, "code": code}
        for source, path, line, code in sorted(unique)
    ]


def _details(rows: list[tuple[Source, str, Detail]]) -> list[Json]:
    rows.sort(key=lambda r: (r[2].stamp, r[0], r[1], str(r[2].path), r[2].line))
    return [
        {
            "source": source,
            "session_id": session_id,
            "path": str(item.path),
            "line_number": item.line,
            "timestamp": item.stamp.isoformat(),
            "kind": item.kind,
            "output_tokens": item.tokens,
            "reason": item.reason,
        }
        for source, session_id, item in rows
    ]


def _collect(group: Group, source: Source) -> Totals:
    if source == "codex":
        codex.collect(group)
    else:
        dsh.collect(group)
    for stream in group.files:
        group.errors.extend(stream.errors)
    # An identity change at EOF invalidates even rows read before detection.
    # A bad record or damaged compressed tail, by contrast, leaves valid rows usable.
    changed = {e.path for e in group.errors if e.code == "source_changed"}
    if changed:
        group.details = [d for d in group.details if d.path not in changed]
    return Totals(group.details, not group.errors)


def _groups(batch: Batch, query: Query) -> dict[tuple[Source, str], Group]:
    groups: dict[tuple[Source, str], Group] = defaultdict(lambda: Group(query.filters))
    for item in batch.items:
        header = item.session.header
        if item.errors:
            groups[header.source, header.session_id].errors.extend(item.errors)
    for session in batch.candidates():
        header = session.header
        groups[header.source, header.session_id].files.append(Stream(session))
    return groups


def summarize(query: Query, batch: Batch) -> tuple[int, Object]:
    found = batch.discovery
    platforms: dict[Source, Totals] = {}
    errors = list(found.errors)
    roots: dict[Source, Path | None] = {"codex": query.codex_home, "dsh": query.dsh_root}
    for name, root in roots.items():
        if root is not None:
            platforms[name] = Totals()
            if name not in found.available_sources:
                errors.append(Issue("source_unavailable", root, "No usable source", source=name))
    for issue in errors:
        # Index diagnostics are exclusively Codex; root diagnostics are tagged by discovery.
        platforms[issue.source or "codex"].complete = False

    rows: list[tuple[Source, str, Detail]] = []
    sessions: list[Json] = []
    for (source, session_id), group in sorted(_groups(batch, query).items()):
        subtotal = _collect(group, source)
        if not group.details and subtotal.complete:
            continue
        platforms[source].include(subtotal)
        sessions.append({"source": source, "session_id": session_id, **subtotal.as_json()})
        rows.extend((source, session_id, detail) for detail in group.details)
        errors.extend(Issue(e.code, e.path, e.message, e.line_number, source) for e in group.errors)

    total = Totals()
    for values in platforms.values():
        total.include(values)
    code = int(bool(errors)) if found.available_sources else 2
    return code, {
        "schema_version": 1,
        "status": ("completed", "partial_failure", "unavailable")[code],
        "filters": {"source": query.source, **query.filters.as_json()},
        "results": _details(rows),
        "sessions": sessions,
        "sources": [{"source": k, **v.as_json()} for k, v in platforms.items()],
        "summary": total.as_json(),
        "warnings": _diagnostics(found.warnings),
        "errors": _diagnostics(errors),
    }


def report(query: Query) -> tuple[int, Object]:
    found = discover(codex_home=query.codex_home, dsh_root=query.dsh_root)
    return summarize(query, scan(found, query.filters, strategy="usage_evidence"))
