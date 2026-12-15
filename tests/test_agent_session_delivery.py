from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_session.main import main
from agent_session.models import obj

from tests.test_agent_session import MILLISECONDS, STAMP, codex_message, dsh_message, write_session

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_two_commands_reconcile_same_window(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    codex, dsh = tmp_path / "codex", tmp_path / "dsh"
    write_session(
        codex,
        rows=[
            codex_message(stamp="2026-11-18T23:59:59Z"),
            {
                "type": "token_usage_record",
                "timestamp": STAMP,
                "payload": {
                    "response_id": "one",
                    "usage": {"output_tokens": 80, "input_tokens": 10},
                },
            },
        ],
    )
    call = dsh_message(2, source="model", role="assistant")
    obj(call["data"]).update(turn=1, step=1, usage={"outputTokens": 120})
    message = obj(obj(call["data"])["message"])
    obj(message["source"])["model"] = "sample"
    message["content"] = [{"type": "tool-call", "args": "private-sentinel"}]
    write_session(
        dsh,
        "dsh",
        compressed=True,
        rows=[
            {"type": "turn/start", "time": MILLISECONDS, "data": {"turn": 1}},
            dsh_message(1),
            call,
            {
                "type": "turn/end",
                "time": MILLISECONDS,
                "data": {"turn": 1, "reason": {"kind": "completed"}},
            },
        ],
    )
    write_session(dsh / "other", "dsh", header_values={"id": "unanswered"}, rows=[dsh_message()])
    args = [
        "--codex-home",
        str(codex),
        "--dsh-root",
        str(dsh),
        "--since",
        "2026-11-19T00:00:00Z",
        "--until",
        "2026-11-20T00:00:00Z",
    ]
    assert main(["scan", *args]) == 0
    scan = json.loads(capsys.readouterr().out)
    assert {row["session_id"] for row in scan["results"]} == {"session-one", "unanswered"}
    assert all(row["source"] == "dsh" for row in scan["results"])
    assert main(["usage", *args]) == 0
    captured = capsys.readouterr()
    assert "private-sentinel" not in captured.out + captured.err
    data = json.loads(captured.out)
    assert data["filters"] == scan["filters"]
    assert [row["output_tokens"] for row in data["results"]] == [80, 120]
    summary = data["summary"]
    expected = 200
    assert summary["known_output_tokens"] == expected
    assert summary["output_distribution"]["p50"] == data["results"][0]["output_tokens"]
    for key in ("sessions", "sources", "projects", "dates", "models"):
        assert sum(g["known_output_tokens"] for g in data[key]) == expected
        assert sum(g["call_count"] for g in data[key]) == len(data["results"])
    assert data["model_coverage"] == {"known_count": 1, "unknown_count": 1, "share": 0.5}
    stats = data["efficiency"]
    assert (stats["question_count"], stats["turn_count"], stats["unassigned_call_count"]) == (
        2,
        1,
        1,
    )
    assert stats["tool_call_count"] == 1
