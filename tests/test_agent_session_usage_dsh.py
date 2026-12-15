from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from agent_session.discovery import discover
from agent_session.filters import compile_filters
from agent_session.models import obj
from agent_session.usage.common import Group, Stream
from agent_session.usage.dsh import collect

from tests.test_agent_session import MILLISECONDS, STAMP, dsh_message, write_session

if TYPE_CHECKING:
    from pathlib import Path

    from agent_session.models import Json, Object


def _model(seq: int, tokens: Json, *, offset: int = 0, inputs: int = 10) -> Object:
    row = dsh_message(seq, source="model", role="assistant")
    row["time"] = MILLISECONDS + offset
    data = obj(row["data"])
    if tokens is None:
        data["interrupted"] = True
    else:
        data["usage"] = {"outputTokens": tokens, "inputTokens": inputs}
    return row


def _collect(root: Path, *, since: str | None = None) -> Group:
    files = discover(dsh_root=root).files
    group = Group(compile_filters(since=since), [Stream(file) for file in files])
    collect(group)
    return group


@pytest.mark.parametrize(("old", "new", "start"), [(0, 3, 9), (3, 4, 1)])
def test_migrated_prefix_keeps_longer_copy_and_locations(
    tmp_path: Path, old: int, new: int, start: int
) -> None:
    write_session(tmp_path, "dsh", version=old, rows=[_model(1, 5, offset=-1), _model(2, 7)])
    current = write_session(
        tmp_path,
        "dsh",
        version=new,
        compressed=True,
        rows=[
            dsh_message(),
            _model(start, 5, offset=-1),
            _model(start + 1, 7),
            _model(start + 2, 7),
        ],
    )
    group = _collect(tmp_path, since=STAMP)
    assert not group.errors
    assert [(d.path, d.line, d.tokens) for d in group.details] == [(current, 4, 7), (current, 5, 7)]


def test_same_version_seq_and_equal_length_version_tie(tmp_path: Path) -> None:
    write_session(tmp_path, "dsh", version=3, rows=[_model(1, 2), _model(1, 2)])
    higher = write_session(tmp_path, "dsh", rows=[_model(7, 2)])
    group = _collect(tmp_path)
    assert not group.errors
    assert [d.path for d in group.details] == [higher]


def test_seq_conflicts_missing_seq_and_unknown_usage(tmp_path: Path) -> None:
    no_seq = _model(1, 1)
    del no_seq["seq"]
    rows = [
        no_seq,
        _model(2, 8),
        _model(2, 9),
        _model(3, 0),
        _model(4, None),
        _model(5, tokens=True),
    ]
    write_session(tmp_path, "dsh", rows=rows)
    group = _collect(tmp_path)
    assert [(d.tokens, d.reason) for d in group.details] == [
        (0, None),
        (None, "missing_usage"),
        (None, "missing_usage"),
    ]
    assert [e.code for e in group.errors] == [
        "missing_seq",
        "identity_conflict",
        "missing_usage",
        "missing_usage",
    ]


def test_divergent_usage_before_window_invalidates_matching_tail(tmp_path: Path) -> None:
    for version in (0, 3, 4):
        rows = [_model(1, 4, offset=-2), _model(2, 5, inputs=version, offset=-1), _model(3, 8)]
        write_session(tmp_path, "dsh", version=version, rows=rows)
    group = _collect(tmp_path)
    assert [d.tokens for d in group.details] == [4]
    assert [e.code for e in group.errors] == ["identity_conflict"]
    assert not _collect(tmp_path, since=STAMP).details


def test_incomplete_copy_limits_count_to_proven_prefix(tmp_path: Path) -> None:
    write_session(tmp_path, "dsh", version=0, rows=[_model(2, 5)], tail=b"broken\n")
    write_session(tmp_path, "dsh", rows=[_model(4, 5), _model(5, 7)])
    group = _collect(tmp_path)
    assert [d.tokens for d in group.details] == [5]
    assert [e.code for e in group.errors] == ["identity_conflict"]
    assert any(stream.errors for stream in group.files)


def test_excludes_seed_replacement_and_background_summary(tmp_path: Path) -> None:
    replacement = _model(2, 3)
    replacement["surfaceOp"] = {"op": "replace"}
    summary: Object = {
        "type": "compaction/summary",
        "seq": 3,
        "data": {"usage": {"outputTokens": 8}},
    }
    write_session(
        tmp_path,
        "dsh",
        header_values={"seedLength": 2},
        rows=[_model(1, 4), replacement, summary, _model(4, 9)],
    )
    group = _collect(tmp_path)
    assert not group.errors
    assert [d.tokens for d in group.details] == [9]
