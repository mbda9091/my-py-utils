from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from itertools import pairwise
from typing import TYPE_CHECKING

from agent_session.models import natural, obj, text

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from agent_session.history import PresetState
    from agent_session.models import Json, Object
    from agent_session.scan.messages import Event

    from .common import Group

_USAGE = {
    "input_tokens": "inputTokens",
    "output_tokens": "outputTokens",
    "total_tokens": "totalTokens",
    "reasoning_tokens": "reasoningTokens",
    "cache_read_tokens": "cacheReadTokens",
    "cache_write_tokens": "cacheWriteTokens",
}


@dataclass(frozen=True)
class Fact:
    """Only scalar evidence survives iteration; never retain the summary or error text."""

    path: Path
    line: int
    stamp: datetime | None
    identifier: str | None
    status: str | None
    values: Object
    segment: int

    @classmethod
    def extract(cls, event: Event, path: Path, preset: PresetState) -> Fact:
        data = obj(event.row.get("data"))
        identifier = text(data.get("compactionId"))
        if event.row["type"] == "compaction/end":
            status = "normal"
            if "error" in data:
                status = "failed" if isinstance(data["error"], str) else "unknown"
            return cls(
                path,
                event.line,
                event.stamp,
                identifier,
                status,
                {"agent_preset": preset.current},
                preset.segment,
            )
        usage = obj(data.get("usage"))
        values: Object = {name: natural(usage.get(key)) for name, key in _USAGE.items()}
        values.update(
            agent_preset=preset.current,
            provider=text(data.get("provider")),
            model=text(data.get("model")),
            shadowed_tokens=natural(data.get("shadowedTokenCount")),
            summary_max_tokens=natural(data.get("maxTokens")) or None,
        )
        return cls(path, event.line, event.stamp, identifier, None, values, preset.segment)


@dataclass
class _Record:
    summaries: list[Fact] = field(default_factory=list[Fact])
    ends: list[Fact] = field(default_factory=list[Fact])

    def resolve(self) -> tuple[Fact, datetime | None, str, Object, set[str]]:
        # A late end never moves a summary into a different query window.
        anchors = self.summaries or self.ends
        anchor = min(anchors, key=lambda f: (f.path, f.line))
        stamp = anchor.stamp
        codes: set[str] = set()
        if any(f.stamp != stamp for f in anchors):
            stamp = None
            codes.add("identity_conflict")
        statuses = {f.status for f in self.ends}
        status = "unknown"
        if len(statuses) > 1:
            codes.add("identity_conflict")
        elif statuses:
            status = self.ends[0].status or "unknown"
            if status == "unknown":
                codes.add("invalid_end")
        values = anchor.values.copy()
        for key, value in anchor.values.items():
            if any(f.values[key] != value for f in anchors):
                values[key] = None
                codes.add("preset_conflict" if key == "agent_preset" else "identity_conflict")
        return anchor, stamp, status, values, codes


def _metrics(values: Object, codes: set[str]) -> Object:
    usage = {key: values.get(key) for key in _USAGE}
    total = natural(usage["total_tokens"])
    output = natural(usage["output_tokens"])
    cap = natural(values.get("summary_max_tokens"))
    usage["effective_input_tokens"] = None
    if total is not None and output is not None:
        if total < output:
            codes.add("invalid_token_total")
        else:
            usage["effective_input_tokens"] = total - output
    if cap and output is not None and output > cap:
        codes.add("over_cap")
    return {
        "provider": values.get("provider"),
        "model": values.get("model"),
        "shadowed_tokens": values.get("shadowed_tokens"),
        "request_usage": usage,
        "tuning": {
            "summary_max_tokens": cap,
            "output_budget_utilization": output / cap if cap and output is not None else None,
            "interval_ms": None,
            "requests_between_compactions": None,
        },
    }


@dataclass
class _Sample:
    stamp: datetime
    anchor: Fact
    row: Object
    segments: dict[Path, set[int]]

    def continues(self, previous: _Sample) -> bool:
        # At least one copy must witness both endpoints, and no shared copy
        # may show an intervening switch, even if it switched back.
        shared = self.segments.keys() & previous.segments.keys()
        return (
            bool(shared)
            and self.row["agent_preset"] == previous.row["agent_preset"]
            and all(len(self.segments[path] | previous.segments[path]) == 1 for path in shared)
        )


@dataclass
class Compactions:
    rows: list[Object] = field(default_factory=list["Object"])
    preset_intervals: dict[str, list[Object]] = field(default_factory=dict[str, list["Object"]])
    diagnostics: list[Json] = field(default_factory=list["Json"])
    complete: bool = True
    invalid_total: bool = False

    def _note(self, code: str, session: str, fact: Fact) -> None:
        self.diagnostics.append(
            {
                "code": code,
                "session_id": session,
                "compaction_id": fact.identifier,
                "path": str(fact.path),
                "line_number": fact.line,
            }
        )
        if code in {"missing_compaction_id", "identity_conflict", "unattributed_time"}:
            self.complete = False
        if code == "invalid_token_total":
            self.invalid_total = True

    def _records(self, session: str, group: Group) -> list[_Record]:
        records: dict[str, _Record] = defaultdict(_Record)
        changed = {issue.path for issue in group.errors if issue.code == "source_changed"}
        if group.compaction_only:
            for issue in group.errors:
                self.diagnostics.append(
                    {
                        "code": issue.code,
                        "path": str(issue.path),
                        "line_number": issue.line_number,
                        "session_id": session,
                    }
                )
        for stream in group.files:
            if stream.session.header.path in changed:
                continue
            for fact in stream.compactions:
                if fact.identifier is None:
                    if fact.stamp is None or group.filters.contains(fact.stamp):
                        self._note("missing_compaction_id", session, fact)
                    continue
                record = records[fact.identifier]
                (record.summaries if fact.status is None else record.ends).append(fact)
        return list(records.values())

    def collect(self, session: str, group: Group) -> None:
        # Missing ordinary usage is not a gap in the event stream or call count.
        incomplete = any(e.code != "missing_usage" for e in group.errors)
        self.complete &= not incomplete
        samples: list[_Sample] = []
        gaps = any(not stream.complete for stream in group.files)
        for record in self._records(session, group):
            anchor, stamp, status, values, codes = record.resolve()
            if stamp is None:
                gaps |= bool(record.summaries)
                self._note("unattributed_time", session, anchor)
                if group.filters.timed:
                    continue
            elif not group.filters.contains(stamp):
                continue
            row: Object = {
                "session_id": session,
                "compaction_id": anchor.identifier,
                "path": str(anchor.path),
                "line_number": anchor.line,
                "timestamp": stamp.isoformat() if stamp else None,
                "has_summary": bool(record.summaries),
                "agent_preset": values["agent_preset"],
                "end_status": status,
                **_metrics(values, codes),
            }
            for code in sorted(codes):
                self._note(code, session, anchor)
            self.rows.append(row)
            if record.summaries and stamp:
                copies: dict[Path, set[int]] = defaultdict(set)
                for fact in record.summaries:
                    copies[fact.path].add(fact.segment)
                samples.append(_Sample(stamp, anchor, row, copies))
        if len(samples) > 1:
            self._intervals(session, group, samples, gaps=gaps, incomplete=incomplete)

    def _intervals(
        self,
        session: str,
        group: Group,
        samples: list[_Sample],
        *,
        gaps: bool,
        incomplete: bool,
    ) -> None:
        calls = sorted(d.stamp for d in group.details)
        samples.sort(key=lambda sample: sample.stamp)
        for previous, current in pairwise(samples):
            start, stop = previous.stamp, current.stamp
            first, last = previous.anchor, current.anchor
            tuning = obj(current.row["tuning"])
            preset = text(current.row["agent_preset"])
            if preset and current.continues(previous):
                self.preset_intervals.setdefault(preset, []).append(tuning)
            if gaps or start == stop or (first.path == last.path and first.line > last.line):
                self._note("ambiguous_interval", session, last)
                continue
            tuning["interval_ms"] = round((stop - start).total_seconds() * 1000)
            left, right = bisect_left(calls, start), bisect_right(calls, stop)
            if incomplete or (left < right and (calls[left] == start or calls[right - 1] == stop)):
                self._note("ambiguous_interval", session, last)
                continue
            tuning["requests_between_compactions"] = right - left
