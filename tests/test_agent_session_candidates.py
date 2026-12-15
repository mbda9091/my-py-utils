from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from agent_session.discovery import discover
from agent_session.filters import compile_filters
from agent_session.reader import SessionReader
from agent_session.scan.service import scan

from tests.test_agent_session import STAMP, codex_message, dsh_message, write_session

if TYPE_CHECKING:
    from pathlib import Path

    from agent_session.models import Object, Source

WINDOW = compile_filters(since="2026-11-19T00:00:00Z", until="2026-11-20T00:00:00Z")
USAGE: Object = {
    "type": "token_usage_record",
    "timestamp": STAMP,
    "payload": {"usage": {"output_tokens": 10}},
}
LIMITS: Object = {
    "type": "event_msg",
    "timestamp": STAMP,
    "payload": {"type": "token_count", "info": None, "rate_limits": {"plan_type": "plus"}},
}
SNAPSHOT: Object = {
    "type": "event_msg",
    "timestamp": STAMP,
    "payload": {"type": "token_count", "info": {"last_token_usage": {"output_tokens": 10}}},
}


@pytest.mark.parametrize(
    ("source", "row", "dialogue", "usage"),
    [
        ("codex", USAGE, "miss", "hit"),
        ("codex", SNAPSHOT, "miss", "hit"),
        ("codex", LIMITS, "miss", "miss"),
        ("codex", codex_message(), "hit", "miss"),
        ("codex", codex_message(role="assistant"), "hit", "hit"),
        ("dsh", dsh_message(), "hit", "miss"),
        ("dsh", dsh_message(source="model", role="assistant"), "hit", "hit"),
    ],
)
def test_candidate_strategies(
    tmp_path: Path, source: Source, row: Object, dialogue: str, usage: str
) -> None:
    write_session(tmp_path, source, rows=[row])
    found = discover(codex_home=tmp_path) if source == "codex" else discover(dsh_root=tmp_path)
    assert scan(found, WINDOW).items[0].state == dialogue
    batch = scan(found, WINDOW, strategy="usage_evidence")
    assert batch.items[0].state == usage
    assert batch.candidates() == (found.files if usage == "hit" else [])
    assert not batch.errors


def test_usage_crosses_midnight_and_stops_at_first_hit(tmp_path: Path) -> None:
    before = codex_message(role="assistant", stamp="2026-11-18T23:59:59Z")
    after = {**USAGE, "timestamp": "2026-11-19T00:00:01Z"}
    upper = {**USAGE, "timestamp": "2026-11-20T00:00:00Z"}
    write_session(tmp_path, rows=[before, upper, after, USAGE], tail=b"broken\n")
    batch = scan(discover(codex_home=tmp_path), WINDOW, strategy="usage_evidence")
    (item,) = batch.items
    assert item.match is not None
    first_usage_line = 4
    assert item.match.line_number == first_usage_line
    assert not batch.errors


@pytest.mark.parametrize("with_hit", [False, True])
def test_invalid_record_never_discards_candidate(tmp_path: Path, *, with_hit: bool) -> None:
    tail = b"broken\n" + (json.dumps(USAGE).encode() + b"\n" if with_hit else b"")
    write_session(tmp_path, tail=tail)
    found = discover(codex_home=tmp_path)
    batch = scan(found, WINDOW, strategy="usage_evidence")
    (item,) = batch.items
    assert item.state == ("hit" if with_hit else "indeterminate")
    assert [error.code for error in item.errors] == ["invalid_record"]
    assert batch.errors == item.errors
    assert batch.candidates() == found.files


def test_unknown_usage_time_and_discovery_error(tmp_path: Path) -> None:
    path = write_session(tmp_path, rows=[{**USAGE, "timestamp": None}])
    path.with_name("invalid.jsonl").write_bytes(b"{}\n")
    found = discover(codex_home=tmp_path)
    batch = scan(found, WINDOW, strategy="usage_evidence")
    (item,) = batch.items
    assert item.state == "indeterminate"
    assert item.errors
    assert found.errors
    assert all(error in batch.errors for error in [*found.errors, *item.errors])
    assert batch.candidates() == found.files


def test_seeded_history_is_not_usage_evidence(tmp_path: Path) -> None:
    inherited = dsh_message(source="model", role="assistant")
    boundary: Object = {"type": "session/end-seed", "seq": 1, "data": {"inherited": True}}
    write_session(
        tmp_path,
        "dsh",
        compressed=True,
        header_values={"isSeeded": True},
        rows=[inherited, boundary, dsh_message(2)],
    )
    batch = scan(discover(dsh_root=tmp_path), WINDOW, strategy="usage_evidence")
    assert batch.items[0].state == "miss"
    assert not batch.errors


def test_usage_ignores_user_context_but_reports_unknown_model_origin(tmp_path: Path) -> None:
    write_session(tmp_path, "dsh", rows=[dsh_message(source="plugin:role-agent")])
    assert scan(discover(dsh_root=tmp_path), WINDOW, "usage_evidence").items[0].state == "miss"
    write_session(tmp_path, "dsh", rows=[dsh_message(source="unknown", role="assistant")])
    batch = scan(discover(dsh_root=tmp_path), WINDOW, "usage_evidence")
    assert batch.items[0].state == "indeterminate"
    assert [issue.code for issue in batch.errors] == ["ambiguous_message_origin"]


def test_candidates_include_only_related_misses(tmp_path: Path) -> None:
    hit = write_session(tmp_path, rows=[USAGE])
    sibling = write_session(tmp_path / "archived_sessions", rows=[codex_message()])
    other = write_session(tmp_path / "sessions" / "other", header_values={"id": "different"})
    batch = scan(discover(codex_home=tmp_path), WINDOW, strategy="usage_evidence")
    assert {item.session.header.path: item.state for item in batch.items} == {
        hit: "hit",
        sibling: "miss",
        other: "miss",
    }
    assert {file.header.path for file in batch.candidates()} == {hit, sibling}


def test_unfiltered_candidates_do_not_read_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_session(tmp_path, rows=[USAGE])

    def unexpected(_: SessionReader) -> None:
        pytest.fail("unexpected body scan")

    monkeypatch.setattr(SessionReader, "records", unexpected)
    found = discover(codex_home=tmp_path)
    batch = scan(found, compile_filters(), strategy="usage_evidence")
    assert batch.items[0].state == "unfiltered"
    assert batch.candidates() == found.files
