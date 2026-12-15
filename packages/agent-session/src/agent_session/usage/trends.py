from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass, fields
from typing import TYPE_CHECKING

from .activity import Link
from .common import Usage

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_session.models import Json, Object, Source

    from .common import Detail


NO_LINK = Link()


@dataclass(frozen=True)
class Call:
    source: Source
    session_id: str
    item: Detail
    cwd: str | None
    local_date: str
    utc_offset: str
    link: Link = NO_LINK

    @classmethod
    def create(
        cls, source: Source, session_id: str, item: Detail, cwd: str | None, link: Link = NO_LINK
    ) -> Call:
        local = item.stamp.astimezone()
        return cls(
            source,
            session_id,
            item,
            cwd,
            local.date().isoformat(),
            local.isoformat(timespec="seconds")[19:],
            link,
        )

    def as_json(self) -> Object:
        return {
            "source": self.source,
            "session_id": self.session_id,
            "path": str(self.item.path),
            "line_number": self.item.line,
            "timestamp": self.item.stamp.isoformat(),
            "kind": self.item.kind,
            "output_tokens": self.item.tokens,
            "reason": self.item.reason,
            "cwd": self.cwd,
            "local_date": self.local_date,
            "utc_offset": self.utc_offset,
            "turn_id": self.link.turn,
            "step": self.link.step,
            "tool_call": self.link.tool,
            **asdict(self.item.usage),
        }


def metrics(calls: list[Call]) -> Object:
    result: Object = {}
    for field in fields(Usage):
        values: list[int] = [
            v for call in calls if (v := getattr(call.item.usage, field.name)) is not None
        ]
        result[field.name] = {
            "known_count": len(values),
            "unknown_count": len(calls) - len(values),
            "known_sum": sum(values) if values else None,
        }
    return {
        "call_count": len(calls),
        "session_count": len({(c.source, c.session_id) for c in calls}),
        "metrics": result,
    }


def trends(calls: list[Call], summarize: Callable[[list[Call]], Object]) -> Object:
    projects: dict[str | None, list[Call]] = defaultdict(list)
    dates: dict[str, list[Call]] = defaultdict(list)
    for call in calls:
        projects[call.cwd].append(call)
        dates[call.local_date].append(call)
    daily: list[Json] = []
    for day, rows in sorted(dates.items()):
        daily.append(
            {
                "local_date": day,
                "utc_offsets": [*sorted({c.utc_offset for c in rows})],
                **summarize(rows),
            }
        )
    return {
        "projects": [
            {"cwd": cwd, **summarize(projects[cwd])}
            for cwd in sorted(projects, key=lambda p: p or "")
        ],
        "dates": daily,
    }
