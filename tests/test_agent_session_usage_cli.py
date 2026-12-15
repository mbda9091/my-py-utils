from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING

import pytest
from agent_session.arguments import parse
from agent_session.main import main
from agent_session.models import obj

from tests.test_agent_session import (
    INVALID_ARGUMENTS,
    STAMP,
    codex_message,
    dsh_message,
    write_session,
)

if TYPE_CHECKING:
    from pathlib import Path

    from agent_session.models import Object

MIDNIGHT = "2026-11-19T00:00:00Z"
INTERRUPTED = 130


def _record(response: str, stamp: str, tokens: int) -> Object:
    return {
        "type": "token_usage_record",
        "timestamp": stamp,
        "payload": {
            "thread_id": "session-one",
            "turn_id": "turn-one",
            "response_id": response,
            "usage": {"output_tokens": tokens},
        },
    }


def _totals(count: int, tokens: int, unknown: int = 0, *, complete: bool = True) -> Object:
    return {
        "known_count": count,
        "unknown_count": unknown,
        "known_output_tokens": tokens,
        "complete": complete,
    }


@pytest.mark.parametrize(
    ("window", "amounts", "total"),
    [
        ([], [80, 120, 300], 500),
        (["--until", MIDNIGHT], [80, 120], 200),
        (["--since", MIDNIGHT], [300], 300),
        (["--since", MIDNIGHT, "--until", "2026-11-19T00:01:00Z"], [300], 300),
    ],
)
def test_usage_crosses_midnight(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    window: list[str],
    amounts: list[int],
    total: int,
) -> None:
    rows = [codex_message(stamp="2026-11-18T23:59:55Z")]
    for index, tokens in enumerate((80, 120)):
        stamp = f"2026-11-18T23:59:{56 + index}Z"
        rows.append(_record(f"call-{index}", stamp, tokens))
        rows.append(
            {
                "type": "response_item",
                "timestamp": stamp,
                "payload": {
                    "type": "function_call_output",
                    "output": "private-tool-result",
                },
            }
        )
    rows.append(_record("answer", MIDNIGHT, 300))
    write_session(tmp_path, rows=rows)
    args = ["usage", "--source", "codex", "--codex-home", str(tmp_path), *window]
    assert main(args) == 0
    captured = capsys.readouterr()
    assert "private-tool-result" not in captured.out + captured.err
    result = json.loads(captured.out)
    assert result["status"] == "completed"
    assert [item["output_tokens"] for item in result["results"]] == amounts
    assert _totals(len(amounts), total).items() <= result["summary"].items()
    assert not result["errors"]


def test_usage_mixed_sources_and_privacy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    user = codex_message()
    obj(user["payload"])["content"] = "private-body"
    tool: Object = {"type": "function_call", "arguments": "private-arguments"}
    codex = write_session(
        tmp_path,
        header_values={"title": "private-title", "cwd": None},
        rows=[user, {"type": "response_item", "payload": tool}, _record("r", STAMP, 80)],
    )
    assistant = dsh_message(source="model", role="assistant")
    obj(assistant["data"])["usage"] = {"outputTokens": 80}
    dsh = write_session(tmp_path, "dsh", compressed=True, rows=[assistant])
    assert main(["usage", "--codex-home", str(tmp_path), "--dsh-root", str(tmp_path)]) == 0
    captured = capsys.readouterr()
    for sentinel in ("private-title", "private-arguments", "private-body"):
        assert sentinel not in captured.out + captured.err
    result = json.loads(captured.out)
    assert result["schema_version"] == 1
    assert result["filters"]["source"] == "all"
    assert result["filters"]["since"] is result["filters"]["until"] is None
    assert _totals(2, 160).items() <= result["summary"].items()
    assert [(r["source"], r["kind"], r["path"], r["line_number"]) for r in result["results"]] == [
        ("codex", "codex_record", str(codex), 4),
        ("dsh", "dsh_message", str(dsh), 2),
    ]
    for item in result["results"]:
        assert datetime.fromisoformat(item["timestamp"]) == datetime.fromisoformat(STAMP)
        assert item["reason"] is None
        assert item["session_id"] == "session-one"
    for key in ("sources", "sessions"):
        expected = [{"source": source, **_totals(1, 80)} for source in ("codex", "dsh")]
        if key == "sessions":
            for group in expected:
                group["session_id"] = "session-one"
        for actual, required in zip(result[key], expected, strict=True):
            assert required.items() <= actual.items()


def test_usage_partial_preserves_known_totals(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_session(tmp_path, rows=[_record("r", STAMP, 80)])
    write_session(tmp_path, "dsh", rows=[dsh_message(role="assistant", source="model")])
    assert main(["usage", "--codex-home", str(tmp_path), "--dsh-root", str(tmp_path)]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "partial_failure"
    assert _totals(1, 80, 1, complete=False).items() <= result["summary"].items()
    assert result["results"][1]["output_tokens"] is None
    assert result["results"][1]["reason"] == "missing_usage"
    assert "missing_usage" in {error["code"] for error in result["errors"]}
    for key in ("sources", "sessions"):
        assert {item["source"]: item["complete"] for item in result[key]} == {
            "codex": True,
            "dsh": False,
        }


def test_usage_reports_broken_tail_after_match(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assistant = dsh_message(role="assistant", source="model")
    obj(assistant["data"])["usage"] = {"outputTokens": 80}
    path = write_session(tmp_path, "dsh", compressed=True, rows=[assistant])
    with path.open("ab") as stream:
        stream.write(b"private-broken-frame")
    args = ["usage", "--source", "dsh", "--dsh-root", str(tmp_path), "--since", MIDNIGHT]
    assert main(args) == 1
    captured = capsys.readouterr()
    assert "private-broken-frame" not in captured.out + captured.err
    result = json.loads(captured.out)
    assert _totals(1, 80, complete=False).items() <= result["summary"].items()
    assert result["errors"]


def test_usage_missing_roots_vs_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    assert main(["usage"]) == INVALID_ARGUMENTS
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "unavailable"
    assert _totals(0, 0, complete=False).items() <= result["summary"].items()
    assert {e["source"] for e in result["errors"] if e["code"] == "source_unavailable"} == {
        "codex",
        "dsh",
    }
    write_session(tmp_path, rows=[_record("r", STAMP, 80)])
    assert main(["usage"]) == 1
    partial = json.loads(capsys.readouterr().out)
    assert _totals(1, 80, complete=False).items() <= partial["summary"].items()
    assert main(["usage", "--source", "codex", "--until", MIDNIGHT]) == 0
    empty = json.loads(capsys.readouterr().out)
    assert empty["results"] == empty["sessions"] == []
    assert _totals(0, 0).items() <= empty["summary"].items()
    (only,) = empty["sources"]
    assert {"source": "codex", **_totals(0, 0)}.items() <= only.items()


def test_usage_and_scan_share_query(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "fallback"))
    options = [
        "--codex-home",
        str(tmp_path),
        "--dsh-root",
        str(tmp_path),
        "--directory",
        "/a",
        "--directory",
        "/projects",
        "--since",
        MIDNIGHT,
        "--until",
        STAMP,
    ]
    for args in (
        [],
        options,
        [*options, "--exact-directory"],
        ["--source", "dsh"],
        ["--source", "codex"],
    ):
        assert parse(["usage", *args]) == replace(parse(["scan", *args]), action="usage")
    assert parse(["usage"]).codex_home == tmp_path / "fallback"
    assert parse(["usage", *options]).codex_home == tmp_path
    assert parse(["usage", "--source", "dsh"]).codex_home is None
    assert parse(["usage", "--source", "codex"]).dsh_root is None


def test_usage_intersects_directories_with_time(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_session(tmp_path, rows=[_record("before", MIDNIGHT, 80), _record("at", STAMP, 120)])
    args = [
        "usage",
        "--source",
        "codex",
        "--codex-home",
        str(tmp_path),
        "--directory",
        "/other",
        "--directory",
        "/projects",
        "--since",
        STAMP,
    ]
    assert main(args) == 0
    assert _totals(1, 120).items() <= json.loads(capsys.readouterr().out)["summary"].items()
    assert main([*args, "--exact-directory"]) == 0
    assert json.loads(capsys.readouterr().out)["results"] == []


@pytest.mark.parametrize("action", ["scan", "usage"])
def test_cli_rejects_invalid_options_before_discovery(
    action: str, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agent_session.main.discover", pytest.fail)
    monkeypatch.setattr("agent_session.usage.service.discover", pytest.fail)
    for options in (
        ["--exact-directory"],
        ["--until", "bad"],
        ["--dsh-root", str(tmp_path / "absent")],
    ):
        with pytest.raises(SystemExit) as caught:
            main([action, *options])
        assert caught.value.code == INVALID_ARGUMENTS
        captured = capsys.readouterr()
        assert not captured.out
        assert captured.err
    with pytest.raises(SystemExit) as help_exit:
        main([action, "--help"])
    assert help_exit.value.code == 0


def test_usage_interruption(monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupt(_query: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr("agent_session.main.report", interrupt)
    assert main(["usage"]) == INTERRUPTED


def test_distribution_uses_calls_not_session_means(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_session(tmp_path, rows=[_record("one", STAMP, 80), _record("two", STAMP, 120)])
    last = dsh_message(source="model", role="assistant")
    obj(last["data"])["usage"] = {"outputTokens": 300}
    write_session(tmp_path, "dsh", rows=[last, dsh_message(1, source="model", role="assistant")])
    assert main(["usage", "--codex-home", str(tmp_path), "--dsh-root", str(tmp_path)]) == 1
    data = json.loads(capsys.readouterr().out)
    dist = data["summary"]["output_distribution"]
    assert dist["mean"] == pytest.approx(500 / 3)
    assert [dist[k] for k in ("min", "max", "p50", "p90", "p95", "p99")] == [
        80,
        300,
        120,
        300,
        300,
        300,
    ]
    for group in [data["summary"], *data["sources"], *data["sessions"]]:
        buckets = group["output_distribution"]["buckets"]
        assert sum(b["count"] for b in buckets) == group["known_count"]
        assert sum(b["share"] for b in buckets) == 1
