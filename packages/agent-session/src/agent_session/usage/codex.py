from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_session.models import natural, obj, text

from .common import Detail, Usage

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from agent_session.models import Json
    from agent_session.scan.messages import Event

    from .common import Group, Stream

_FIELDS = (
    "output_tokens",
    "input_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "reasoning_output_tokens",
    "total_tokens",
)
_Vector = tuple[int | None, ...]


def _vector(value: Json) -> _Vector:
    data = obj(value)
    return tuple(natural(data.get(key)) for key in _FIELDS)


@dataclass(frozen=True, slots=True)
class _Sample:
    path: Path = field(compare=False)
    line: int = field(compare=False)
    stamp: datetime | None
    key: str | int | None
    usage: _Vector
    reason: str | None = None
    total: _Vector | None = None

    def matches(self, group: Group) -> bool:
        return self.stamp is not None and group.filters.contains(self.stamp)

    def emit(self, group: Group) -> None:
        if self.stamp is not None:
            kind = "codex_record" if self.total is None else "codex_count"
            tokens = self.usage[0] if self.reason is None else None
            # The previous count is only a baseline, never a substitute for this call.
            usage = Usage(*self.usage[1:]) if self.reason != "unreliable_count" else Usage()
            group.add(Detail(self.path, self.line, self.stamp, kind, tokens, self.reason, usage))


@dataclass(slots=True)
class _File:
    records: list[_Sample] = field(default_factory=list[_Sample])
    counts: list[_Sample] = field(default_factory=list[_Sample])
    fork: bool = False
    assistant: tuple[Path, int] | None = None

    def snapshot(self, path: Path, event: Event) -> None:
        info = obj(obj(event.row.get("payload")).get("info"))
        total = _vector(info.get("total_token_usage"))
        usage = _vector(info.get("last_token_usage"))
        previous = self.counts[-1] if self.counts else None
        baseline = previous.total if previous else None
        before = baseline[0] if baseline else 0
        if baseline == total and total[0] is not None and previous and previous.usage == usage:
            return
        # Even an unreliable delta provides the next baseline if its total is valid.
        valid = (
            total != baseline
            and total[0] is not None
            and before is not None
            and total[0] - before == usage[0]
        )
        reason = None if valid else "unreliable_count"
        self.counts.append(
            _Sample(path, event.line, event.stamp, event.position, usage, reason, total)
        )


def _read(group: Group, stream: Stream) -> _File:
    header = stream.session.header
    path = header.path
    data = _File(fork="forked_from_id" in header.data)
    for event in stream.events:
        if event.kind == "codex_count":
            data.snapshot(path, event)
            continue
        in_window = event.stamp is not None and group.filters.contains(event.stamp)
        if event.kind == "assistant":
            if in_window and data.assistant is None:
                data.assistant = (path, event.line)
            continue
        payload = obj(event.row.get("payload"))
        if data.fork and payload.get("thread_id") != header.session_id:
            if in_window:
                group.error("ambiguous_usage_origin", path, event.line)
            continue
        usage = _vector(payload.get("usage"))
        key = text(payload.get("response_id"))
        reason = "missing_usage" if usage[0] is None else None
        if key is None:
            reason = "missing_response_id"
        data.records.append(_Sample(path, event.line, event.stamp, key, usage, reason))
    return data


def _unique(group: Group, rows: list[_Sample]) -> list[_Sample]:
    by_key: dict[str | int, list[_Sample]] = defaultdict(list)
    result: list[_Sample] = []
    for row in rows:
        if row.key is None:
            result.append(row)
        else:
            by_key[row.key].append(row)
    for copies in by_key.values():
        if all(item == copies[0] for item in copies):
            result.append(min(copies, key=lambda r: (str(r.path), r.line)))
        elif match := next((r for r in copies if r.matches(group)), None):
            group.error("identity_conflict", match.path, match.line)
    return result


def _coverage(group: Group, data: _File, records: list[_Sample]) -> None:
    # Compare complete vectors, not deltas: counters can reset independently of usage.
    # Repeated primary IDs must not mask an unmatched second count.
    unique = {row.key: row for row in records if row.key is not None}
    covered = Counter(row.usage for row in unique.values())
    covered.update(row.usage for row in records if row.key is None)
    extras = Counter(row.usage for row in data.counts) - covered
    # No way to tell which equal snapshot is extra; check the whole window, not just the tail.
    for count in data.counts:
        if count.usage in extras and count.matches(group):
            group.error("mixed_coverage", count.path, count.line)
            del extras[count.usage]


def _legacy(group: Group, files: list[_File]) -> list[_Sample]:
    sequences = [data.counts for data in files if data.counts and not data.fork]
    for data in files:
        if data.fork and (match := next((r for r in data.counts if r.matches(group)), None)):
            group.error("ambiguous_usage_origin", match.path, match.line)
    if not sequences:
        return []
    if all(seq == sequences[0] for seq in sequences):
        return _unique(group, min(sequences, key=lambda seq: str(seq[0].path)))
    # Without stable ordinals, a different file cannot prove an additional call.
    keyed: list[_Sample] = []
    for seq in sequences:
        for row in seq:
            if row.key is not None:
                keyed.append(row)
            elif row.matches(group):
                group.error("identity_conflict", row.path, row.line)
    return _unique(group, keyed)


def collect(group: Group) -> None:
    files = [_read(group, stream) for stream in group.files]
    primary = [row for data in files for row in data.records]
    if primary:
        rows = _unique(group, primary)
        for data in files:
            if data.counts:
                _coverage(group, data, data.records or rows)
    else:
        rows = _legacy(group, files)
        if not any(data.counts for data in files):
            for data in files:
                if data.assistant:
                    group.error("missing_usage", *data.assistant)
                    break
    for row in rows:
        row.emit(group)
