from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_session.history import PresetState
from agent_session.models import Issue, ScanError, text
from agent_session.scan.messages import events
from agent_session.scan.service import open_session

from .compactions import Fact

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import datetime
    from pathlib import Path

    from agent_session.filters import Filters
    from agent_session.models import SessionFile
    from agent_session.scan.messages import Event

    from .activity import Tracker


@dataclass(frozen=True)
class Usage:
    input_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    reasoning_tokens: int | None = None
    total_tokens: int | None = None


@dataclass(frozen=True)
class Detail:
    path: Path
    line: int
    stamp: datetime
    kind: str
    tokens: int | None
    reason: str | None = None
    usage: Usage = Usage()


@dataclass
class Stream:
    session: SessionFile
    tracker: Tracker | None = None
    errors: list[Issue] = field(default_factory=list[Issue])
    complete: bool = False
    compactions: list[Fact] = field(default_factory=list[Fact])

    @property
    def events(self) -> Iterator[Event]:
        try:
            with open_session(self.session) as reader:
                requests = self.tracker is not None or reader.source == "dsh"
                preset = PresetState(text(self.session.header.data.get("agentPreset")))
                for event in events(reader, usage=True, requests=requests, preset=preset):
                    if event.kind == "compaction":
                        self.compactions.append(Fact.extract(event, reader.path, preset))
                        continue
                    if self.tracker:
                        self.tracker.observe(event)
                    if event.kind not in ("user", "boundary"):
                        yield event
                self.errors.extend(reader.errors)
                if self.tracker and not any(e.code == "source_changed" for e in reader.errors):
                    self.tracker.finish()
                self.complete = reader.complete and not self.errors
        except ScanError as error:
            self.errors.append(error.issue)
        except OSError:
            self.errors.append(Issue("file_read_error", self.session.header.path, "Read failed"))


@dataclass
class Group:
    """All eligible copies of one platform session, before time filtering."""

    filters: Filters
    files: list[Stream] = field(default_factory=list[Stream])
    details: list[Detail] = field(default_factory=list[Detail])
    compaction_only: bool = False
    errors: list[Issue] = field(default_factory=list[Issue])

    def error(self, code: str, path: Path, line: int | None = None) -> None:
        self.errors.append(Issue(code, path, "Usage coverage gap", line))

    def add(self, detail: Detail) -> None:
        if self.filters.contains(detail.stamp):
            self.details.append(detail)
            if detail.reason:
                self.error(detail.reason, detail.path, detail.line)
