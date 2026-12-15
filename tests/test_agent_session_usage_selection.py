from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from agent_session.arguments import parse
from agent_session.discovery import discover
from agent_session.models import obj
from agent_session.reader import SessionReader
from agent_session.scan.service import Batch, Decision, scan
from agent_session.usage.service import summarize

from tests.test_agent_session import codex_message, write_session
from tests.test_agent_session_candidates import LIMITS, USAGE

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from agent_session.models import Object

RECORD: Object = {**USAGE, "payload": {"response_id": "r", "usage": {"output_tokens": 9}}}
START = "2026-11-19T00:00:00Z"


def test_candidate_and_full_history_agree(tmp_path: Path) -> None:
    before = codex_message(role="assistant", stamp="2026-11-18T23:59:59Z")
    after: Object = {**RECORD, "timestamp": "2026-11-20T00:00:01Z"}
    samples: list[list[Object]] = [
        [before, RECORD],
        [RECORD],
        [LIMITS],
        [codex_message()],
        [codex_message(role="assistant")],
        [{**RECORD, "timestamp": None}],
        [after, RECORD],
        [before],
    ]
    for index, rows in enumerate(samples):
        write_session(
            tmp_path / "sessions" / str(index), rows=rows, header_values={"id": str(index)}
        )
    write_session(tmp_path, tail=b"bad\n" + json.dumps(RECORD).encode() + b"\n")
    query = parse(
        [
            "usage",
            "--source",
            "codex",
            "--codex-home",
            str(tmp_path),
            "--since",
            START,
            "--until",
            "2026-11-20T00:00:00Z",
        ]
    )
    found = discover(codex_home=tmp_path)
    batch = scan(found, query.filters, "requests")
    original = scan(found, query.filters, "usage_evidence")
    assert len(batch.candidates()) == len(original.candidates()) + 1
    reference = Batch([Decision(f) for f in found.files], {}, [], found)
    code, data = summarize(query, batch)
    assert (code, data) == summarize(query, reference)
    assert code == 1
    errors = data["errors"]
    assert isinstance(errors, list)
    assert sum(obj(issue)["code"] == "invalid_record" for issue in errors) == 1
    assert len(batch.candidates()) < len(found.files)


@pytest.mark.parametrize("timed", [False, True])
def test_statistics_reads_each_candidate_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, timed: bool
) -> None:
    hit = write_session(tmp_path, rows=[RECORD, codex_message()])
    miss = write_session(
        tmp_path / "sessions" / "other", rows=[codex_message()], header_values={"id": "other"}
    )
    query = parse(
        [
            "usage",
            "--source",
            "codex",
            "--codex-home",
            str(tmp_path),
            *(["--since", START] if timed else []),
        ]
    )
    original = SessionReader.records
    reads: list[tuple[Path, int]] = []

    def trace(reader: SessionReader) -> Iterator[tuple[int, Object]]:
        for line, row in original(reader):
            reads.append((reader.path, line))
            yield line, row

    monkeypatch.setattr(SessionReader, "records", trace)
    batch = scan(discover(codex_home=tmp_path), query.filters, "usage_evidence")
    assert sorted(reads) == (sorted([(hit, 2), (miss, 2)]) if timed else [])
    reads.clear()
    with hit.open("ab") as stream:
        stream.write(b"bad appended tail\n")
    code, data = summarize(query, batch)
    assert code == 0
    assert obj(data["summary"])["known_count"] == 1
    assert sorted(reads) == sorted([(hit, 2), (hit, 3)] + ([] if timed else [(miss, 2)]))


def test_lost_candidate_retains_incomplete_session(tmp_path: Path) -> None:
    path = write_session(tmp_path, rows=[RECORD])
    query = parse(["usage", "--source", "codex", "--codex-home", str(tmp_path), "--since", START])
    batch = scan(discover(codex_home=tmp_path), query.filters, "usage_evidence")
    path.write_bytes(b"")
    code, data = summarize(query, batch)
    assert code == 1
    assert data["results"] == []
    sessions = data["sessions"]
    assert isinstance(sessions, list)
    assert obj(sessions[0])["complete"] is False
    assert obj(data["summary"])["complete"] is False


def test_changed_source_at_eof_discards_provisional_details(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write_session(tmp_path, rows=[RECORD])
    query = parse(["usage", "--source", "codex", "--codex-home", str(tmp_path)])
    batch = scan(discover(codex_home=tmp_path), query.filters, "usage_evidence")
    original = SessionReader.records

    def change(reader: SessionReader) -> Iterator[tuple[int, Object]]:
        for pair in original(reader):
            yield pair
            path.write_bytes(b"")

    monkeypatch.setattr(SessionReader, "records", change)
    code, data = summarize(query, batch)
    assert code == 1
    assert data["results"] == []
    errors = data["errors"]
    assert isinstance(errors, list)
    assert [obj(e)["code"] for e in errors] == ["source_changed"]
