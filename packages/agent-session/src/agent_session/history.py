from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .models import Issue, natural, obj, text

if TYPE_CHECKING:
    from collections.abc import Iterator

    from .models import Header, Object
    from .reader import SessionReader


def _seed_cut(reader: SessionReader, header: Header) -> int | None:
    legacy = natural(header.data.get("seedLength"))
    if legacy is not None:
        return legacy - 1
    if header.data.get("isSeeded") is not True:
        return -1
    cut = None
    for _, row in reader.records():
        if row.get("type") == "session/end-seed" and obj(row.get("data")).get("inherited") is True:
            cut = natural(row.get("seq"))
    if not reader.complete:
        return None
    if cut is None:
        reader.complete = False
        reader.errors.append(
            Issue("missing_seed_boundary", reader.path, "Seeded history has no inherited boundary")
        )
        return None
    reader.rewind()
    return cut


def _supported_history(reader: SessionReader, header: Header) -> bool:
    if header.source == "codex" and header.data.get("history_mode") not in (
        None,
        "legacy",
        "paginated",
    ):
        reader.errors.append(
            Issue("unsupported_history_mode", reader.path, "Unsupported Codex history mode")
        )
        return False
    return True


def _after_seed_cut(reader: SessionReader, seq: int | None, cut: int, line: int) -> bool:
    if cut < 0:
        return True
    if seq is None:
        reader.errors.append(
            Issue("ambiguous_message_origin", reader.path, "Missing seeded event seq", line)
        )
        return False
    return seq > cut


@dataclass
class PresetState:
    """File-local selection history, including inherited and out-of-window records."""

    current: str | None
    segment: int = 0
    line: int = 1

    def observe(self, line: int, row: Object) -> None:
        # A skipped malformed line could have changed the preset.
        if line != self.line + 1:
            self.current = None
            self.segment += 1
        self.line = line
        if row.get("type") == "agent-preset/selected":
            selected = text(obj(row.get("data")).get("agentPreset"))
            if selected != self.current:
                self.segment += 1
                self.current = selected


def live_records(
    reader: SessionReader, header: Header, *, preset: PresetState | None = None
) -> Iterator[tuple[int, Object]]:
    if not _supported_history(reader, header):
        return
    cut = _seed_cut(reader, header) if header.source == "dsh" else -1
    if cut is None:
        return
    for line, row in reader.records():
        if header.source == "dsh":
            if preset is not None:
                preset.observe(line, row)
            if not _after_seed_cut(reader, natural(row.get("seq")), cut, line):
                continue
        elif obj(row.get("metadata")).get("retained_source") or row.get("replayed") is True:
            continue
        yield line, row
