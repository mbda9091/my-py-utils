from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_session.discovery import discover
from agent_session.models import Issue
from agent_session.scan.service import scan

from . import codex, compaction_report, dsh
from .activity import Activity, Link, Tracker, origin
from .common import Group, Stream
from .compactions import Compactions
from .distribution import distribution
from .efficiency import efficiency
from .trends import Call, metrics, trends

if TYPE_CHECKING:
    from pathlib import Path

    from agent_session.arguments import Query
    from agent_session.models import Json, Object, Source
    from agent_session.scan.service import Batch


@dataclass
class Totals:
    calls: list[Call] = field(default_factory=list[Call])
    complete: bool = True

    def include(self, other: Totals) -> None:
        self.calls.extend(other.calls)
        self.complete &= other.complete

    def as_json(self) -> Object:
        known = [d.item.tokens for d in self.calls if d.item.tokens is not None]
        return {
            "known_count": len(known),
            "unknown_count": len(self.calls) - len(known),
            "known_output_tokens": sum(known),
            "output_distribution": distribution(known),
            **metrics(self.calls),
            "complete": self.complete,
        }


def _diagnostics(issues: list[Issue]) -> list[Json]:
    # Discovery and both passes can encounter the same bad line.
    unique = {(i.source or "codex", str(i.path), i.line_number or 0, i.code) for i in issues}
    return [
        {"source": source, "path": path, "line_number": line or None, "code": code}
        for source, path, line, code in sorted(unique)
    ]


def _collect(group: Group, activity: Activity) -> Totals:
    source, session_id = activity.source, activity.session_id
    for stream in group.files:
        stream.tracker = Tracker(activity, stream.session.header, group.filters)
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
    cwd = {f.session.header.path: f.session.cwd for f in group.files}
    return Totals(
        [
            Call.create(
                source, session_id, d, cwd[d.path], activity.links.get((d.path, d.line), Link())
            )
            for d in group.details
        ],
        not group.errors,
    )


def _groups(batch: Batch, query: Query) -> dict[tuple[Source, str], Group]:
    groups: dict[tuple[Source, str], Group] = defaultdict(lambda: Group(query.filters))
    for item in batch.items:
        header = item.session.header
        if item.errors:
            groups[header.source, header.session_id].errors.extend(item.errors)
    for session in batch.candidates():
        header = session.header
        groups[header.source, header.session_id].files.append(Stream(session))
    # A compression-only hit must include all its versions without creating an Activity.
    extra = {
        d.session.header.session_id
        for d in batch.items
        if d.compaction and ("dsh", d.session.header.session_id) not in groups
    }
    for item in batch.items:
        header = item.session.header
        if header.source == "dsh" and header.session_id in extra:
            group = groups[header.source, header.session_id]
            group.compaction_only = True
            group.files.append(Stream(item.session))
    return groups


def _platforms(query: Query, batch: Batch) -> tuple[dict[Source, Totals], list[Issue]]:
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
    return platforms, errors


def summarize(query: Query, batch: Batch) -> tuple[int, Object]:
    found = batch.discovery
    platforms, errors = _platforms(query, batch)
    incomplete: set[tuple[Source, str]] = set()
    sessions: list[Json] = []
    activities: list[Activity] = []
    compactions = Compactions(complete="dsh" in platforms and platforms["dsh"].complete)
    for (source, session_id), group in sorted(_groups(batch, query).items()):
        if group.compaction_only:
            for stream in group.files:
                deque(stream.events, maxlen=0)
                group.errors.extend(stream.errors)
            compactions.collect(session_id, group)
            continue
        activity = Activity(source, session_id, origin(group.files[0].session.header))
        subtotal = _collect(group, activity)
        if source == "dsh":
            compactions.collect(session_id, group)
        activities.append(activity)
        if not group.details and subtotal.complete:
            continue
        platforms[source].include(subtotal)
        sessions.append({"source": source, "session_id": session_id, **subtotal.as_json()})
        if not subtotal.complete:
            incomplete.add((source, session_id))
        errors.extend(Issue(e.code, e.path, e.message, e.line_number, source) for e in group.errors)

    total = Totals()
    for values in platforms.values():
        total.include(values)

    def breakdown(calls: list[Call]) -> Object:
        complete = all((c.source, c.session_id) not in incomplete for c in calls)
        return Totals(calls, complete).as_json()

    total.calls.sort(
        key=lambda c: (c.item.stamp, c.source, c.session_id, str(c.item.path), c.item.line)
    )
    code = int(bool(errors)) if found.available_sources else 2
    result: Object = {
        "schema_version": 1,
        "status": ("completed", "partial_failure", "unavailable")[code],
        "filters": {"source": query.source, **query.filters.as_json()},
        "results": [c.as_json() for c in total.calls],
        "efficiency": efficiency(total.calls, activities),
        **trends(total.calls, breakdown),
        "sessions": sessions,
        "sources": [{"source": k, **v.as_json()} for k, v in platforms.items()],
        "summary": total.as_json(),
        "warnings": _diagnostics(found.warnings),
        "errors": _diagnostics(errors),
    }
    if "dsh" in platforms:
        dsh_totals = platforms["dsh"]
        compactions.rows.sort(
            key=lambda row: (
                row["timestamp"] is None,
                str(row["timestamp"]),
                str(row["session_id"]),
                str(row["compaction_id"]),
            )
        )
        result["compactions"] = compaction_report.report(
            compactions.rows,
            dsh_totals.calls,
            compactions.diagnostics,
            complete=compactions.complete,
            invalid_total=compactions.invalid_total,
        )
    return code, result


def report(query: Query) -> tuple[int, Object]:
    found = discover(codex_home=query.codex_home, dsh_root=query.dsh_root)
    return summarize(query, scan(found, query.filters, strategy="requests"))
