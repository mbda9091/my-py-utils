from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from .models import normalize

if TYPE_CHECKING:
    from collections.abc import Sequence

    from .models import Json, Object

DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")


def _boundary(value: str | None, *, upper: bool) -> tuple[datetime | None, str | None]:
    if value is None:
        return None, None
    value = value.strip()
    try:
        if DATE.fullmatch(value):
            day = date.fromisoformat(value)
            if upper:
                day += timedelta(days=1)
            # Convert each local calendar boundary independently, including its DST offset.
            local = datetime.combine(day, time.min).astimezone()
            return local.astimezone(UTC), local.isoformat()
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is not None:
            return stamp.astimezone(UTC), None
    except (ValueError, OverflowError, OSError):
        pass
    msg = "Time must be YYYY-MM-DD or an ISO 8601 datetime with a timezone"
    raise ValueError(msg)


@dataclass(frozen=True)
class Filters:
    directories: tuple[Path, ...] = ()
    exact: bool = False
    since: datetime | None = None
    until: datetime | None = None
    local_date_boundaries: dict[str, Json] = field(default_factory=dict[str, "Json"])

    @property
    def timed(self) -> bool:
        return self.since is not None or self.until is not None

    def directory_reason(self, cwd: str | None) -> str | None:
        if not self.directories:
            return None
        if cwd is None:
            return "unknown_cwd_excluded_files"
        path = Path(cwd)
        if any(
            path == directory or (not self.exact and path.is_relative_to(directory))
            for directory in self.directories
        ):
            return None
        return "directory_excluded_files"

    def contains(self, stamp: datetime) -> bool:
        return (self.since is None or stamp >= self.since) and (
            self.until is None or stamp < self.until
        )

    def as_json(self) -> Object:
        return {
            "directories": [str(path) for path in self.directories],
            "directory_match": "exact" if self.exact else "descendants",
            "since": self.since.isoformat() if self.since is not None else None,
            "until": self.until.isoformat() if self.until is not None else None,
            "local_date_boundaries": self.local_date_boundaries,
        }


def compile_filters(
    directories: Sequence[str] = (),
    *,
    exact: bool = False,
    since: str | None = None,
    until: str | None = None,
) -> Filters:
    if any(not value.strip() for value in directories):
        msg = "Directories must not be empty"
        raise ValueError(msg)
    if exact and not directories:
        msg = "--exact-directory requires --directory"
        raise ValueError(msg)
    lower, local_lower = _boundary(since, upper=False)
    upper, local_upper = _boundary(until, upper=True)
    if lower is not None and upper is not None and lower >= upper:
        msg = "--since must be earlier than the effective --until boundary"
        raise ValueError(msg)
    locals_: dict[str, Json] = {}
    if local_lower is not None:
        locals_["since"] = local_lower
    if local_upper is not None:
        locals_["until"] = local_upper
    return Filters(
        tuple(dict.fromkeys(normalize(path) for path in directories)), exact, lower, upper, locals_
    )
