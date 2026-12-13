from __future__ import annotations

import json
from pathlib import Path

from conftest import SECRET
from harness.tracing import TraceRecorder, new_run_id, redact_text, sanitize
from test_agent_loop import FINAL, call, make_agent

REQUIRED_FIELDS = {"run_id", "event_id", "seq", "timestamp", "event_type"}


def read_events(run_dir: Path) -> list[dict]:
    return [json.loads(line) for line in (run_dir / "events.jsonl").read_text().splitlines()]


def test_events_are_valid_jsonl_with_required_fields(config, tmp_path) -> None:
    steps = [
        {"tool_calls": [call("a", "read_file", path="lib/src/di/injector.dart"),
                        call("b", "read_file", path=".env")]},
        {"stop_reason": "end_turn", "text": FINAL},
    ]  # fmt: skip
    agent, _, rec = make_agent(config, steps, tmp_path)
    result = agent.run("task")
    events = read_events(result.run_dir)
    assert events == rec.events
    assert all(set(e) >= REQUIRED_FIELDS for e in events)
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    assert len({e["event_id"] for e in events}) == len(events)
    types = [e["event_type"] for e in events]
    assert types[0] == "run_started" and types[1] == "context_constructed"
    assert types[-1] == "run_completed"
    for required in ["model_request_started", "model_response_received", "tool_call_proposed",
                     "tool_authorization_evaluated", "tool_execution_started",
                     "tool_execution_completed", "tool_execution_rejected"]:  # fmt: skip
        assert required in types
    started = events[0]
    for key in ["harness_version", "model", "config_sha256", "repository_revision",
                "exclusion_policy_version", "transmission_authorized"]:  # fmt: skip
        assert key in started
    ctx = events[1]
    assert len(ctx["prompt_template_sha256"]) == 64 and ctx["prompt_version"] == "0.1.0"


def test_unique_run_ids() -> None:
    ids = {new_run_id() for _ in range(500)}
    assert len(ids) == 500


def test_run_directory_collision_fails(tmp_path) -> None:
    TraceRecorder("same", tmp_path).close()
    import pytest

    with pytest.raises(FileExistsError):
        TraceRecorder("same", tmp_path)


def test_counters_match_events(config, tmp_path) -> None:
    steps = [
        {"tool_calls": [call("a", "list_files"), call("b", "read_file", path="../x"),
                        call("c", "nope")]},
        {"tool_calls": [call("d", "read_file", path="missing.dart")]},
        {"stop_reason": "end_turn", "text": FINAL},
    ]  # fmt: skip
    agent, _, rec = make_agent(config, steps, tmp_path)
    result = agent.run("task")
    events = read_events(result.run_dir)
    count = lambda t: sum(e["event_type"] == t for e in events)  # noqa: E731
    tc = result.summary["tool_calls"]
    assert tc["proposed"] == count("tool_call_proposed") == 4
    assert tc["executed"] == count("tool_execution_completed") == 2
    assert tc["rejected"] == count("tool_execution_rejected") == 2
    assert tc["failed"] == 1
    assert tc["proposed"] == tc["executed"] + tc["rejected"]
    executed_ids = {
        e["tool_use_id"] for e in events if e["event_type"] == "tool_execution_completed"
    }
    rejected_ids = {
        e["tool_use_id"] for e in events if e["event_type"] == "tool_execution_rejected"
    }
    assert executed_ids == {"a", "d"} and rejected_ids == {"b", "c"}


def test_summary_file(config, tmp_path) -> None:
    steps = [
        {
            "stop_reason": "end_turn",
            "text": FINAL,
            "usage": {"input_tokens": 10, "output_tokens": 5},
        }
    ]
    agent, _, _ = make_agent(config, steps, tmp_path)
    result = agent.run("task")
    summary = json.loads((result.run_dir / "summary.json").read_text())
    assert summary == result.summary
    for key in ["duration_seconds", "model_requests", "termination_reason", "final_response_path",
                "tokens", "tool_calls", "config_sha256", "prompt"]:  # fmt: skip
        assert key in summary
    assert summary["tokens"]["input"] == 10 and summary["tokens"]["output"] == 5
    assert summary["cost"].startswith("not computed")


def test_usage_marked_unavailable_when_not_reported(config, tmp_path) -> None:
    agent, _, _ = make_agent(config, [{"stop_reason": "end_turn", "text": FINAL}], tmp_path)
    tokens = agent.run("task").summary["tokens"]
    assert tokens["source"] == "partial:unavailable" or tokens["source"].endswith("unavailable")
    assert tokens["responses_without_usage"] == 1


def test_source_content_not_stored_by_default(config, tmp_path) -> None:
    steps = [
        {"tool_calls": [call("a", "read_file", path="lib/src/notification/notification_service.dart")]},
        {"stop_reason": "end_turn", "text": FINAL},
    ]  # fmt: skip
    agent, _, _ = make_agent(config, steps, tmp_path)
    result = agent.run("task")
    raw = (result.run_dir / "events.jsonl").read_text()
    assert "requestPermission" not in raw  # file body never written to the trace
    assert "result_payload" not in raw


def test_redaction_of_secrets() -> None:
    samples = {
        "key sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUV": "sk-ant-api03",
        "Authorization: Bearer abcdefghijklmnopqrstuvwxyz123": "abcdefghijklmnop",
        "AKIAABCDEFGHIJKLMNOP": "AKIAABCDEFGHIJKLMNOP",
        "password = hunter2hunter2": "hunter2hunter2",
        "-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----": "MIIabc",
        "api_key: 'abc123def456'": "abc123def456",
    }
    for text, secret in samples.items():
        assert secret not in redact_text(text), text


def test_sanitize_bounds_size() -> None:
    out = sanitize({"a": "x" * 10_000, "b": list(range(100))})
    assert len(out["a"]) < 600 and len(out["b"]) == 50


def test_trace_redacts_arguments(config, tmp_path) -> None:
    steps = [
        {"tool_calls": [call("a", "search_code", query="sk-ant-api03-SHOULDNOTAPPEARINTRACE")]},
        {"stop_reason": "end_turn", "text": FINAL},
    ]  # fmt: skip
    agent, _, _ = make_agent(config, steps, tmp_path)
    result = agent.run("task")
    raw = (result.run_dir / "events.jsonl").read_text()
    assert "SHOULDNOTAPPEARINTRACE" not in raw
    assert SECRET not in raw
