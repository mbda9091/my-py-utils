from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest
from agent_session.arguments import parse
from agent_session.usage.service import report

from tests.test_agent_session import STAMP, codex_message, write_session
from tests.test_agent_session_candidates import LIMITS

if TYPE_CHECKING:
    from pathlib import Path

    from agent_session.models import Object

EARLY = "2026-11-18T23:59:00Z"
LATE = "2026-11-20T00:00:00Z"
WINDOW = ("--since", "2026-11-19T00:00:00Z", "--until", LATE)


def _record(key: str | None, output: int, stamp: str = STAMP) -> Object:
    return {
        "type": "token_usage_record",
        "timestamp": stamp,
        "payload": {
            "response_id": key,
            "session_id": "other-session",
            "thread_id": "session-one",
            "usage": {"output_tokens": output},
            "turn_token_usage": {"output_tokens": 500},
            "thread_token_usage": {"output_tokens": 900},
        },
    }


def _count(total: int | None, output: int, stamp: str = STAMP) -> Object:
    return {
        "type": "event_msg",
        "timestamp": stamp,
        "payload": {
            "type": "token_count",
            "info": {
                "last_token_usage": {"output_tokens": output},
                "total_token_usage": {"output_tokens": total},
            },
        },
    }


def _query(home: Path, *args: str, expected: int = 0) -> tuple[list[Object], set[str]]:
    code, data = report(parse(["usage", "--source", "codex", "--codex-home", str(home), *args]))
    assert code == expected, data["errors"]
    errors = {str(e["code"]) for e in cast("list[Object]", data["errors"])}
    return cast("list[Object]", data["results"]), errors


def _archive(home: Path, rows: list[Object]) -> Path:
    path = home / "archived_sessions" / "copy.jsonl"
    path.parent.mkdir()
    path.write_bytes(write_session(home, rows=rows).read_bytes())
    return path


def test_primary_ignores_mirrors_replay_and_wrong_thread(tmp_path: Path) -> None:
    primary = _record("a", 10)
    foreign = _record("foreign", 21)
    cast("Object", foreign["payload"])["thread_id"] = "other-thread"
    rows: list[Object] = [
        foreign,
        {**_record("b", 73), "replayed": True},
        {**_record("c", 22), "metadata": {"retained_source": "fork"}},
        _count(10, 10),
        primary,
        primary,
        LIMITS,
        _count(10, 10),
        _record("d", 10),
    ]
    write_session(tmp_path, rows=rows, header_values={"history_mode": "paginated"})
    result, _ = _query(tmp_path)
    assert [(r["line_number"], r["output_tokens"]) for r in result] == [(6, 10), (10, 10)]
    assert all(r["kind"] == "codex_record" for r in result)


def test_snapshot_baselines_repeats_limits_and_window(tmp_path: Path) -> None:
    rows = [
        _count(7, 7, EARLY),
        _count(7, 7),
        _count(10, 3),
        LIMITS,
        _count(13, 3),
        _count(2, 2),
        _count(5, 3),
        _count(None, 7),
        _count(20, 8),
        _count(22, 2),
        _count(22, 4),
        _count(27, 5, LATE),
    ]
    write_session(tmp_path, rows=rows)
    result, errors = _query(tmp_path, *WINDOW, expected=1)
    assert [r["output_tokens"] for r in result] == [3, 3, None, 3, None, None, 2, None]
    assert errors == {"unreliable_count"}


def test_coverage_checks_vector_and_multiplicity(tmp_path: Path) -> None:
    zero = _count(10, 0)
    info = cast("Object", cast("Object", zero["payload"])["info"])
    info["total_token_usage"] = {"output_tokens": 10, "input_tokens": 5}
    write_session(tmp_path, rows=[_count(10, 10), zero])
    rows, _ = _query(tmp_path)
    assert [r["output_tokens"] for r in rows] == [10, 0]
    info["last_token_usage"] = {"output_tokens": 0, "input_tokens": 0}
    write_session(tmp_path, rows=[_record("one", 0), _count(10, 10), _record("two", 10), zero])
    rows, errors = _query(tmp_path, expected=1)
    assert errors == {"mixed_coverage"}
    assert [r["output_tokens"] for r in rows] == [0, 10]
    write_session(tmp_path, rows=[_record("a", 5), _count(5, 5), _count(10, 5)])
    assert _query(tmp_path, expected=1)[1] == {"mixed_coverage"}
    write_session(tmp_path, rows=[_record("a", 5), _record("a", 5), _count(5, 5), _count(10, 5)])
    assert _query(tmp_path, expected=1)[1] == {"mixed_coverage"}


def test_primary_precedes_snapshot_across_files_and_time(tmp_path: Path) -> None:
    _archive(tmp_path, [_record("a", 4, EARLY)])
    write_session(tmp_path, rows=[_count(4, 4)])
    assert _query(tmp_path, *WINDOW) == ([], set())
    write_session(tmp_path, rows=[_count(4, 4), _count(9, 5)])
    assert _query(tmp_path, *WINDOW, expected=1) == ([], {"mixed_coverage"})


def test_mixed_coverage_uses_vectors_not_deltas_or_file_order(tmp_path: Path) -> None:
    primary = _record("a", 5)
    write_session(tmp_path, rows=[primary, _count(500, 5), _count(2, 2, LATE)])
    rows, _ = _query(tmp_path, *WINDOW)
    assert [row["output_tokens"] for row in rows] == [5]
    # The second copy is outside the window, but either snapshot could be the surplus.
    write_session(tmp_path, rows=[primary, _count(5, 5), _count(10, 5, LATE)])
    rows, errors = _query(tmp_path, *WINDOW, expected=1)
    assert errors == {"mixed_coverage"}
    assert [row["output_tokens"] for row in rows] == [5]


@pytest.mark.parametrize("row", [_record("a", 5), _count(5, 5), {**_count(5, 5), "ordinal": 2}])
def test_duplicate_and_conflicting_copies(tmp_path: Path, row: Object) -> None:
    archive = _archive(tmp_path, [row])
    result, _ = _query(tmp_path)
    assert [r["path"] for r in result] == [str(archive)]
    write_session(tmp_path, rows=[{**row, "timestamp": EARLY}])
    assert _query(tmp_path, *WINDOW, expected=1) == ([], {"identity_conflict"})


def test_fork_filters_unattributed_output(tmp_path: Path) -> None:
    inherited = _record("missing-thread", 12)
    cast("Object", inherited["payload"]).pop("thread_id")
    header: Object = {"forked_from_id": "old"}
    write_session(tmp_path, header_values=header, rows=[inherited, _record("own", 6)])
    result, errors = _query(tmp_path, expected=1)
    assert [row["output_tokens"] for row in result] == [6]
    assert errors == {"ambiguous_usage_origin"}
    write_session(tmp_path, header_values=header, rows=[_count(3, 3)])
    assert _query(tmp_path, expected=1) == ([], errors)


def test_missing_usage_and_response_id(tmp_path: Path) -> None:
    write_session(tmp_path, rows=[codex_message(role="assistant"), LIMITS])
    assert _query(tmp_path, expected=1) == ([], {"missing_usage"})
    write_session(
        tmp_path, rows=[_record(None, 5), _record("invalid", output=True), _record("ok", 0)]
    )
    rows, errors = _query(tmp_path, expected=1)
    assert errors == {"missing_response_id", "missing_usage"}
    assert [r["reason"] for r in rows] == ["missing_response_id", "missing_usage", None]
    assert [r["output_tokens"] for r in rows] == [None, None, 0]
