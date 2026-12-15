from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest
import zstandard
from agent_session.discovery import discover
from agent_session.models import ScanError, Snapshot
from agent_session.reader import SessionReader

from tests.test_agent_session import dsh_message, write_session

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize("compressed", [False, True])
def test_discovery_bounds_both_passes_and_rewind(tmp_path: Path, *, compressed: bool) -> None:
    row = dsh_message()
    path = write_session(tmp_path, "dsh", compressed=compressed, rows=[row])
    session = discover(dsh_root=tmp_path).files[0]
    assert session.snapshot == Snapshot.from_stat(path.stat())
    assert "snapshot" not in session.as_json()

    for suffix in (b'{"seq":1}\n', b'{"seq":2}\n'):
        with path.open("ab") as output:
            output.write(zstandard.compress(suffix) if compressed else suffix)
        with SessionReader(path, "dsh", snapshot=session.snapshot) as reader:
            assert list(reader.records()) == [(2, row)]
            reader.rewind()
            assert list(reader.records()) == [(2, row)]
            assert reader.complete
    with SessionReader(path, "dsh") as reader:
        assert [data["seq"] for _, data in reader.records()] == [0, 1, 2]


def test_frame_check_stops_at_discovery_size(tmp_path: Path) -> None:
    path = write_session(tmp_path, "dsh", compressed=True, rows=[dsh_message()])
    session = discover(dsh_root=tmp_path).files[0]
    with path.open("ab") as output:
        output.write(b"bad next frame")
    with SessionReader(path, "dsh", snapshot=session.snapshot) as reader:
        assert list(reader.records()) == [(2, dsh_message())]
        assert reader.complete
    with SessionReader(path, "dsh") as reader:
        list(reader.records())
        assert not reader.complete
        assert [issue.code for issue in reader.errors] == ["record_read_error"]


@pytest.mark.parametrize("change", ["replace", "truncate", "touch"])
def test_changed_source_rejected_before_decoding(tmp_path: Path, change: str) -> None:
    path = write_session(tmp_path)
    session = discover(codex_home=tmp_path).files[0]
    if change == "replace":
        replacement = tmp_path / "other"
        replacement.write_bytes(path.read_bytes() + b"{}\n")
        replacement.replace(path)
    elif change == "truncate":
        path.write_bytes(b"")
    else:
        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    with (
        pytest.raises(ScanError) as caught,
        SessionReader(path, "codex", snapshot=session.snapshot),
    ):
        pytest.fail("Changed source was opened")
    assert caught.value.issue.code == "source_changed"


def test_available_sources_count_platforms_not_files_or_roots(tmp_path: Path) -> None:
    dsh = tmp_path / "dsh"
    (tmp_path / "archived_sessions").mkdir()
    only_archive = discover(codex_home=tmp_path, dsh_root=dsh)
    assert only_archive.available_sources == {"codex"}
    assert only_archive.available_roots == 1
    additional_roots = (tmp_path / "sessions", dsh)
    for root in additional_roots:
        root.mkdir()
    both = discover(codex_home=tmp_path, dsh_root=dsh)
    assert both.available_sources == {"codex", "dsh"}
    assert both.available_roots == only_archive.available_roots + len(additional_roots)
    assert not both.files
