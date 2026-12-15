from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_session.models import natural, obj

from .common import Detail, Usage

if TYPE_CHECKING:
    from .common import Group, Stream


@dataclass(frozen=True)
class _Output:
    # Migrated copies may renumber seq; compare the raw time and entire usage instead.
    signature: str
    detail: Detail = field(compare=False)


@dataclass
class _Version:
    rows: dict[int, _Output] = field(default_factory=dict[int, _Output])
    conflicts: set[int] = field(default_factory=set[int])
    gap: int | None = None
    complete: bool = True

    def read(self, stream: Stream, group: Group) -> None:
        path = stream.session.header.path
        for event in stream.events:
            if event.stamp is None or event.position is None:
                if self.gap is None:
                    self.gap = len(self.rows)
                if event.stamp is not None and group.filters.contains(event.stamp):
                    group.error("missing_seq", path, event.line)
                continue
            usage = obj(event.row.get("data")).get("usage")
            tokens = natural(obj(usage).get("outputTokens"))
            detail = Detail(
                path,
                event.line,
                event.stamp,
                "dsh_message",
                tokens,
                "missing_usage" if tokens is None else None,
                Usage(
                    natural(obj(usage).get("inputTokens")),
                    natural(obj(usage).get("cacheReadTokens")),
                    natural(obj(usage).get("cacheWriteTokens")),
                    natural(obj(usage).get("reasoningTokens")),
                    natural(obj(usage).get("totalTokens")),
                ),
            )
            signature = json.dumps((event.row.get("time"), usage), sort_keys=True)
            output = _Output(signature, detail)
            first = self.rows.setdefault(event.position, output)
            if first != output:
                self.conflicts.add(event.position)
                for row in (first, output):
                    if group.filters.contains(row.detail.stamp):
                        group.error("identity_conflict", row.detail.path, row.detail.line)
                        break
        if not stream.complete:
            self._incomplete(stream)

    def _incomplete(self, stream: Stream) -> None:
        self.complete = False
        path = stream.session.header.path
        # A corrupt middle row breaks the prefix even if parsing later resumes.
        bad_line = min((e.line_number for e in stream.errors if e.line_number), default=None)
        if bad_line is not None:
            for i, row in enumerate(self.rows.values()):
                if row.detail.path == path and row.detail.line >= bad_line:
                    if self.gap is None or i < self.gap:
                        self.gap = i
                    break

    def sequence(self, *, comparing: bool) -> list[_Output]:
        result: list[_Output] = []
        for i, (seq, row) in enumerate(self.rows.items()):
            if comparing and (i == self.gap or seq in self.conflicts):
                break
            if seq not in self.conflicts:
                result.append(row)
        return result


def _select(group: Group, versions: dict[int, _Version]) -> list[_Output]:
    sequences = {v: data.sequence(comparing=len(versions) > 1) for v, data in versions.items()}
    chosen = max(sequences, key=lambda v: (len(sequences[v]), v))
    selected = sequences[chosen]
    complete = all(v.complete and v.gap is None and not v.conflicts for v in versions.values())
    if len(versions) == 1 or (
        complete and all(selected[: len(rows)] == rows for rows in sequences.values())
    ):
        return selected

    common = 0
    for column in zip(*sequences.values(), strict=False):
        if any(item != column[0] for item in column):
            break
        common += 1
    for data in versions.values():
        for index, row in enumerate(data.rows.values()):
            if (index >= common or not data.complete) and group.filters.contains(row.detail.stamp):
                group.error("identity_conflict", row.detail.path, row.detail.line)
                return selected[:common]
    return selected[:common]


def collect(group: Group) -> None:
    versions: dict[int, _Version] = {}
    for stream in sorted(group.files, key=lambda file: file.session.header.path):
        version = stream.session.header.version or 0
        versions.setdefault(version, _Version()).read(stream, group)

    for row in _select(group, versions):
        group.add(row.detail)
