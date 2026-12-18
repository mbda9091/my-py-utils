from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

import pytest
from agent_session.main import main
from agent_session.models import obj
from agent_session.reader import SessionReader

from tests.test_agent_session import MILLISECONDS, STAMP, dsh_message, write_session

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path
    from typing import Any

    from agent_session.models import Json, Object

    Run = Callable[..., dict[str, Any]]


@pytest.fixture
def run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Run:
    def invoke(
        *args: str, action: str = "usage", source: str = "dsh", code: int = 0
    ) -> dict[str, Any]:
        roots = ["--dsh-root", str(tmp_path), "--codex-home", str(tmp_path)]
        selection = ["--source", source] if source else []
        assert main([action, *roots, *selection, *args]) == code
        capture = capsys.readouterr()
        assert "private-sentinel" not in capture.out + capture.err
        return json.loads(capture.out)

    return invoke


def _event(seq: int, key: str, kind: str = "summary", **fields: Json) -> Object:
    return {
        "type": f"compaction/{kind}",
        "time": MILLISECONDS + seq * 1000,
        "seq": seq,
        "data": {"compactionId": key, **fields},
    }


def _call(seq: int, total: int) -> Object:
    row = dsh_message(seq, source="model", role="assistant")
    row["time"] = MILLISECONDS + seq * 1000
    obj(row["data"])["usage"] = {"totalTokens": total, "outputTokens": 1}
    return row


def _select(seq: int, preset: Json) -> Object:
    return {**_event(seq, ""), "type": "agent-preset/selected", "data": {"agentPreset": preset}}


def test_preset_history_and_end_anchor(tmp_path: Path, run: Run) -> None:
    rows = [
        _select(1, "inherited"),
        _event(2, "seed"),
        _event(3, "a"),
        _select(4, "standard"),
        _event(5, "a", "end"),
        _event(6, "b", "end"),
        _select(7, preset=False),
        _event(8, "c"),
        _select(9, "gpt"),
        _event(10, "c", "end"),
    ]
    write_session(
        tmp_path,
        "dsh",
        compressed=True,
        rows=rows,
        header_values={"agentPreset": "original", "seedLength": 3},
    )
    stats = run("--since", "2026-11-19T08:00:03Z")["compactions"]
    assert [x["agent_preset"] for x in stats["results"]] == ["inherited", "standard", None]
    assert [x["agent_preset"] for x in stats["presets"]] == ["inherited", "standard", None]
    assert stats["presets"][1]["summary_count"] == 0
    assert stats["presets"][1]["tuning"]["budgets"] == []
    write_session(tmp_path, "dsh", compressed=True, rows=[_select(1, "gpt")])
    assert run("--since", STAMP)["compactions"]["presets"] == []


def test_preset_intervals_do_not_bridge_switches(tmp_path: Path, run: Run) -> None:
    rows = [
        _event(1, "a", provider="p", model="m", maxTokens=100),
        _call(2, 5),
        _event(3, "b", provider="p", model="m", maxTokens=100),
        _select(4, "B"),
        _event(5, "c", provider="p", model="m", maxTokens=200),
        _select(6, "A"),
        _event(7, "d"),
        _select(8, "B"),
        _select(9, "A"),
        _event(10, "e"),
        _select(11, None),
        _event(12, "f"),
        _event(13, "g"),
    ]
    write_session(tmp_path, "dsh", header_values={"agentPreset": "A"}, rows=rows)
    stats = run()["compactions"]
    a, b, unknown = stats["presets"]
    assert [x["summary_count"] for x in stats["presets"]] == [4, 1, 2]
    assert [g["summary_max_tokens"] for g in a["tuning"]["budgets"]] == [100, None]
    assert [g["summary_max_tokens"] for g in b["tuning"]["budgets"]] == [200]
    assert a["tuning"]["intervals"]["requests_between_compactions"]["known_sum"] == 1
    assert a["tuning"]["intervals"]["interval_ms"]["known_count"] == 1
    assert stats["tuning"]["intervals"]["interval_ms"]["known_count"] == len(stats["results"]) - 1
    for group in (b, unknown):
        duration = group["tuning"]["intervals"]["interval_ms"]
        assert duration["known_count"] == duration["unknown_count"] == 0
    window = run("--since", "2026-11-19T08:00:05Z")["compactions"]
    assert window["results"][0]["agent_preset"] == "B"
    assert window["presets"][0]["tuning"]["intervals"]["interval_ms"]["known_count"] == 0


def test_preset_conflict_and_read_gap(tmp_path: Path, run: Run) -> None:
    rows = [_event(1, "a", usage={"totalTokens": 1}), _event(2, "b", "end")]
    write_session(tmp_path, "dsh", version=3, header_values={"agentPreset": "A"}, rows=rows)
    write_session(tmp_path, "dsh", header_values={"agentPreset": "B"}, rows=rows)
    stats = run()["compactions"]
    assert [x["agent_preset"] for x in stats["results"]] == [None, None]
    assert {x["code"] for x in stats["diagnostics"]} == {"preset_conflict"}
    assert stats["summary"]["request_usage"]["total_tokens"]["known_sum"] == 1
    path = write_session(
        tmp_path / "gap",
        "dsh",
        header_values={"id": "gap", "agentPreset": "A"},
        rows=[_event(1, "x")],
    )
    with path.open("ab") as stream:
        stream.write(b"broken\n")
        for row in [_event(2, "y"), _select(3, "C"), _event(4, "z")]:
            stream.write(json.dumps(row).encode() + b"\n")
    gap = run(code=1)["compactions"]
    assert [x["agent_preset"] for x in gap["results"] if x["session_id"] == "gap"] == [
        "A",
        None,
        "C",
    ]


def test_generation_and_end_are_independent(tmp_path: Path, run: Run) -> None:
    failed = _event(4, "b", "end", error="private-sentinel")
    rows: list[Object] = [
        _event(0, "unused", "start"),
        _event(1, "a", summary=[{"type": "text", "text": "private-sentinel"}]),
        _event(2, "a", "end"),
        _event(3, "b", shadowedTokenCount=17, usage={"outputTokens": 7}),
        failed,
        failed,
        _event(5, "c"),
        _event(6, "d", "end", error="private-sentinel"),
        {**dsh_message(7), "surfaceOp": {"op": "replace", "sourceEventSeqs": [999]}},
    ]
    write_session(tmp_path, "dsh", rows=rows)
    result = run()
    assert result["results"] == []
    stats = result["compactions"]
    assert stats["complete"]
    assert {
        "record_count": 4,
        "summary_count": 3,
        "normal_end_count": 1,
        "failed_end_count": 2,
        "unknown_end_count": 1,
        "session_count": 1,
    }.items() <= stats["summary"].items()
    assert [r["end_status"] for r in stats["results"]] == ["normal", "failed", "unknown", "failed"]
    assert stats["results"][-1]["has_summary"] is False
    assert [r["shadowed_tokens"] for r in stats["results"]] == [None, 17, None, None]
    assert {"known_sum": 7, "unknown_count": 2}.items() <= stats["summary"]["request_usage"][
        "output_tokens"
    ].items()
    assert stats["tuning"]["overhead"]["compaction_token_cost_ratio"] is None


def test_usage_is_per_summary_not_per_provider(tmp_path: Path, run: Run) -> None:
    usage: Object = {
        "inputTokens": 3,
        "cacheReadTokens": 6752,
        "cacheWriteTokens": 34033,
        "outputTokens": 3159,
        "totalTokens": 43947,
    }
    rows = [
        _event(1, "a", provider="other", model="m", usage=usage),
        _event(2, "a", "end", error=False),
        _event(3, "b", "end"),
    ]
    write_session(tmp_path, "dsh", rows=rows)
    stats = run()["compactions"]
    first, second = stats["results"]
    assert (first["end_status"], second["end_status"]) == ("unknown", "normal")
    assert first["request_usage"] == {
        "input_tokens": 3,
        "effective_input_tokens": 40788,
        "output_tokens": 3159,
        "total_tokens": 43947,
        "cache_read_tokens": 6752,
        "cache_write_tokens": 34033,
        "reasoning_tokens": None,
    }
    assert stats["diagnostics"]
    assert [m["provider"] for m in stats["models"]] == ["other", None]
    assert stats["tuning"]["overhead"]["compaction"]["unknown_count"] == 1


def test_distribution_and_invalid_totals(tmp_path: Path, run: Run) -> None:
    usages: list[Object] = [
        {"outputTokens": 0, "totalTokens": 0},
        {"outputTokens": 10, "totalTokens": 8},
        {"outputTokens": 20},
        {"outputTokens": 90, "totalTokens": 100},
        {"outputTokens": True, "inputTokens": -1, "totalTokens": 8},
    ]
    rows = [_event(i, str(i), usage=u) for i, u in enumerate(usages)]
    write_session(tmp_path, "dsh", rows=rows)
    stats = run()["compactions"]
    assert {
        "known_count": 4,
        "unknown_count": 1,
        "known_sum": 120,
        "mean": 30,
        "p50": 10,
        "p90": 90,
    }.items() <= stats["summary"]["request_usage"]["output_tokens"].items()
    details = [r["request_usage"] for r in stats["results"]]
    assert [r["effective_input_tokens"] for r in details] == [0, None, None, 10, None]
    assert details[-1]["input_tokens"] is None
    assert "invalid_token_total" in {d["code"] for d in stats["diagnostics"]}
    write_session(tmp_path, "dsh", rows=rows[:2])
    assert run()["compactions"]["tuning"]["overhead"]["compaction_token_cost_ratio"] is None


def test_window_uses_summary_before_end_and_ignores_seed(tmp_path: Path, run: Run) -> None:
    rows = [_event(1, "seed"), _event(2, "a"), _event(86400, "a", "end"), _event(86401, "b", "end")]
    write_session(tmp_path, "dsh", compressed=True, header_values={"seedLength": 2}, rows=rows)
    boundary = "2026-11-20T08:00:00Z"
    early = run("--since", STAMP, "--until", boundary)["compactions"]
    assert [(r["compaction_id"], r["end_status"]) for r in early["results"]] == [("a", "normal")]
    late = run("--since", boundary)["compactions"]
    assert [r["compaction_id"] for r in late["results"]] == ["b"]
    assert run("--directory", "/other")["compactions"]["results"] == []


def test_renumbered_copies_and_conflicts(tmp_path: Path, run: Run) -> None:
    row = _event(1, "a", usage={"totalTokens": 10, "outputTokens": 4})
    end = _event(2, "a", "end")
    write_session(tmp_path, "dsh", version=3, rows=[row, end])
    copy = {**row, "seq": 11}
    write_session(tmp_path, "dsh", compressed=True, rows=[copy, {**end, "seq": 12}])
    assert [r["end_status"] for r in run()["compactions"]["results"]] == ["normal"]
    write_session(tmp_path, "dsh", compressed=True, rows=[copy, _event(2, "a", "end", error="x")])
    stats = run()["compactions"]
    assert [r["end_status"] for r in stats["results"]] == ["unknown"]
    assert stats["results"][0]["request_usage"]["effective_input_tokens"] == 10 - 4
    assert stats["diagnostics"]
    copy["data"] = {"compactionId": "a", "usage": {"totalTokens": 10, "outputTokens": 8}}
    write_session(tmp_path, "dsh", compressed=True, rows=[copy])
    stats = run()["compactions"]
    assert not stats["complete"]
    usage = stats["results"][0]["request_usage"]
    assert usage["total_tokens"] == obj(obj(row["data"])["usage"])["totalTokens"]
    assert usage["output_tokens"] is usage["effective_input_tokens"] is None


def test_unknown_time_and_missing_id(tmp_path: Path, run: Run) -> None:
    rows = [{**_event(1, "a"), "time": None}, _event(2, "a", "end"), _event(3, " ")]
    write_session(tmp_path, "dsh", rows=rows)
    stats = run()["compactions"]
    assert not stats["complete"]
    assert [r["timestamp"] for r in stats["results"]] == [None]
    timed = run("--since", STAMP)["compactions"]
    assert not timed["results"]
    assert {d["code"] for d in timed["diagnostics"]} == {
        "missing_compaction_id",
        "unattributed_time",
    }


@pytest.mark.parametrize("timed", [False, True])
def test_summary_only_reuses_existing_reads(
    tmp_path: Path, run: Run, monkeypatch: pytest.MonkeyPatch, *, timed: bool
) -> None:
    write_session(tmp_path, "dsh", rows=[_event(1, "a")])
    reads: list[int] = []
    original = SessionReader.records

    def trace(reader: SessionReader) -> Iterator[tuple[int, Object]]:
        for line, row in original(reader):
            reads.append(line)
            yield line, row

    monkeypatch.setattr(SessionReader, "records", trace)
    report = run("--since", STAMP) if timed else run()
    assert report["compactions"]["summary"]["summary_count"] == 1
    assert reads == ([2, 2] if timed else [2])


def test_read_gaps_and_source_change(
    tmp_path: Path, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [_event(1, "a")]
    write_session(tmp_path, "dsh", rows=rows, tail=b"broken\n")
    stats = run(code=1)["compactions"]
    assert not stats["complete"]
    assert stats["results"]
    path = write_session(tmp_path, "dsh", rows=rows)
    original = SessionReader.records

    def change(reader: SessionReader) -> Iterator[tuple[int, Object]]:
        for pair in original(reader):
            yield pair
            path.write_bytes(b"")

    monkeypatch.setattr(SessionReader, "records", change)
    changed = run(code=1)["compactions"]
    assert not changed["complete"]
    assert not changed["results"]


def test_intervals_use_generation_not_status(tmp_path: Path, run: Run) -> None:
    rows = [
        _event(1, "a"),
        _call(2, 20),
        _event(2, "x", "end", error="x"),
        _call(3, 30),
        _event(4, "b"),
        _event(4, "b", "end", error="x"),
        _event(5, "c"),
    ]
    write_session(tmp_path, "dsh", rows=rows)
    stats = run()["compactions"]
    tuning = [r["tuning"] for r in stats["results"]]
    assert [t["requests_between_compactions"] for t in tuning] == [None, None, 2, 0]
    assert [t["interval_ms"] for t in tuning] == [None, None, 3000, 1000]
    window = run("--since", "2026-11-19T08:00:04Z")["compactions"]
    expected = {"known_sum": 1000, "known_count": 1, "unknown_count": 0}
    assert expected.items() <= window["tuning"]["intervals"]["interval_ms"].items()
    write_session(tmp_path, "dsh", rows=[_event(1, "a"), _event(1, "b")])
    tied = run()["compactions"]
    assert tied["tuning"]["intervals"]["requests_between_compactions"]["unknown_count"] == 1
    assert "ambiguous_interval" in {d["code"] for d in tied["diagnostics"]}


def test_incomplete_usage_does_not_erase_call_or_summary(tmp_path: Path, run: Run) -> None:
    call = _call(2, 5)
    obj(call["data"]).pop("usage")
    rows = [_event(1, "a"), call, _event(3, "b")]
    write_session(tmp_path, "dsh", rows=rows)
    stats = run(code=1)["compactions"]
    assert stats["complete"]
    assert stats["results"][1]["tuning"]["requests_between_compactions"] == 1
    assert stats["tuning"]["overhead"]["ordinary"]["unknown_count"] == 1
    call["time"] = rows[0]["time"]
    write_session(tmp_path, "dsh", rows=rows)
    assert (
        run(code=1)["compactions"]["results"][1]["tuning"]["requests_between_compactions"] is None
    )


def test_budget_groups_do_not_guess_caps_or_clamp_outliers(tmp_path: Path, run: Run) -> None:
    rows = [
        _event(
            i,
            str(i),
            provider="p",
            model="m",
            maxTokens=cap,
            usage={"outputTokens": 2000, "totalTokens": 2001},
        )
        for i, cap in enumerate([8000, 1000, None])
    ]
    write_session(tmp_path, "dsh", rows=rows)
    stats = run()["compactions"]
    groups = {g["summary_max_tokens"]: g for g in stats["tuning"]["budgets"]}
    assert groups[8000]["output_budget_utilization"]["p95"] == 2000 / 8000
    assert groups[1000]["over_cap_count"] == 1
    assert groups[1000]["output_budget_utilization"]["known_count"] == 0
    assert groups[None]["output_budget_utilization"]["mean"] is None
    assert [r["tuning"]["output_budget_utilization"] for r in stats["results"]] == [0.25, 2, None]
    assert "policy" not in stats["results"][0]
    assert set(stats["tuning"]) == {"budgets", "intervals", "overhead"}


def test_default_and_all_use_only_dsh_for_overhead(tmp_path: Path, run: Run) -> None:
    write_session(
        tmp_path,
        rows=[
            {
                "type": "token_usage_record",
                "timestamp": STAMP,
                "payload": {
                    "response_id": "r",
                    "usage": {"output_tokens": 5, "total_tokens": 5000},
                },
            }
        ],
    )
    write_session(tmp_path / "extra", "dsh", header_values={"id": "other"}, rows=[_call(1, 900)])
    write_session(
        tmp_path, "dsh", rows=[_event(1, "a", usage={"totalTokens": 100, "outputTokens": 4})]
    )
    stats = run()["compactions"]
    assert run(source="")["compactions"] == run(source="all")["compactions"] == stats
    assert "compactions" not in run(source="codex")
    assert stats["tuning"]["overhead"]["compaction_token_cost_ratio"] == 100 / (900 + 100)
    write_session(tmp_path, "dsh", rows=[_event(1, "a")])
    assert run()["compactions"]["tuning"]["overhead"]["compaction_token_cost_ratio"] is None


def test_empty_and_ordinary_reports(tmp_path: Path, run: Run) -> None:
    stats = run()["compactions"]
    assert stats["complete"]
    assert stats["results"] == []
    assert stats["tuning"]["overhead"]["compaction_token_cost_ratio"] is None
    rows = [dsh_message(), _call(1, 100)]
    path = write_session(tmp_path, "dsh", rows=rows)
    original = path.stat()
    ordinary = run()
    assert ordinary.pop("compactions")["tuning"]["overhead"]["compaction_token_cost_ratio"] == 0
    scan = run(action="scan")
    write_session(tmp_path, "dsh", rows=[*rows, _event(2, "a", usage={"outputTokens": 5})])
    os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
    with_summary = run()
    with_summary.pop("compactions")
    assert with_summary == ordinary
    assert run(action="scan") == scan
