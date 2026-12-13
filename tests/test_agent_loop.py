from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from conftest import OUTSIDE, SECRET, write_config
from harness.agent import Agent, TerminationReason
from harness.config import WorkspaceConfig, load_config
from harness.policy import AccessPolicy
from harness.providers.mock import MockProvider
from harness.tools import ToolContext, ToolRegistry
from harness.tracing import TraceRecorder

FINAL = "## Summary\nDone.\n## Verified Findings\n1. x — `lib/a.dart:1-2`\n"


def call(id_: str, name: str, **inp: Any) -> dict[str, Any]:
    return {"id": id_, "name": name, "input": inp}


def make_agent(
    config: WorkspaceConfig, steps: list[dict[str, Any]], tmp_path: Path
) -> tuple[Agent, MockProvider, TraceRecorder]:
    provider = MockProvider(steps)
    policy = AccessPolicy(config.repository.path)
    registry = ToolRegistry.default(ToolContext(policy, config.tools), "python")
    recorder = TraceRecorder("test-run", tmp_path / "runs")
    agent = Agent(config, provider, registry, recorder, sleep=lambda _s: None,
                  record_repo_revision=False)  # fmt: skip
    return agent, provider, recorder


def events_of(recorder: TraceRecorder, event_type: str) -> list[dict[str, Any]]:
    return [e for e in recorder.events if e["event_type"] == event_type]


def tool_results(request_messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    last = request_messages[-1]
    assert last["role"] == "user"
    return last["content"]


# ------------------------------------------------------------------ happy paths


def test_successful_multi_step_investigation(config, tmp_path) -> None:
    steps = [
        {"tool_calls": [call("t1", "search_code", query="NotificationService")]},
        {"tool_calls": [call("t2", "read_file", path="lib/src/notification/notification_service.dart")]},
        {"stop_reason": "end_turn", "text": FINAL},
    ]  # fmt: skip
    agent, provider, rec = make_agent(config, steps, tmp_path)
    result = agent.run("Analyze notification init")

    assert result.termination_reason == TerminationReason.COMPLETED
    assert result.final_text == FINAL
    assert result.summary["tool_calls"] == {
        "proposed": 2, "executed": 2, "rejected": 0, "failed": 0, "rejected_by_reason": {},
        "aborted": 0, "aborted_started": 0, "aborted_not_started": 0,
        "accounting_invariant_holds": True,
        "proposed_by_tool": {"search_code": 1, "read_file": 1},
        "executed_by_tool": {"search_code": 1, "read_file": 1},
    }  # fmt: skip
    assert result.summary["model_turns"] == 3
    assert (tmp_path / "runs/test-run/final_response.md").read_text() == FINAL
    # Conversation shape sent on the final request: user, assistant, user, assistant, user.
    roles = [m["role"] for m in provider.requests[-1].messages]
    assert roles == ["user", "assistant", "user", "assistant", "user"]


def test_multiple_tool_calls_preserve_order_and_ids(config, tmp_path) -> None:
    steps = [
        {"tool_calls": [
            call("id_A", "read_file", path="lib/src/di/injector.dart"),
            call("id_B", "list_files", path="lib"),
            call("id_C", "read_file", path=".env"),
        ]},
        {"stop_reason": "end_turn", "text": FINAL},
    ]  # fmt: skip
    agent, provider, rec = make_agent(config, steps, tmp_path)
    result = agent.run("task")
    results = tool_results(provider.requests[1].messages)
    assert [r["tool_use_id"] for r in results] == ["id_A", "id_B", "id_C"]
    assert [r["is_error"] for r in results] == [False, False, True]
    assert json.loads(results[0]["content"])["path"] == "lib/src/di/injector.dart"
    assert json.loads(results[2]["content"])["error"]["code"] == "excluded_by_policy"
    assert result.summary["tool_calls"]["executed"] == 2
    assert result.summary["tool_calls"]["rejected"] == 1


def test_tool_use_ids_are_echoed_exactly(config, tmp_path) -> None:
    weird = "toolu_01ÄÖ-weird.id"
    steps = [
        {"tool_calls": [call(weird, "list_files")]},
        {"stop_reason": "end_turn", "text": FINAL},
    ]
    agent, provider, _ = make_agent(config, steps, tmp_path)
    agent.run("task")
    assistant = provider.requests[1].messages[1]
    assert assistant["content"][0]["id"] == weird
    assert tool_results(provider.requests[1].messages)[0]["tool_use_id"] == weird


# ------------------------------------------------------------------ failures & rejections


def test_tool_failure_and_recovery(config, tmp_path) -> None:
    steps = [
        {"tool_calls": [call("t1", "read_file", path="lib/does_not_exist.dart")]},
        {"tool_calls": [call("t2", "read_file", path="lib/src/di/injector.dart")]},
        {"stop_reason": "end_turn", "text": FINAL},
    ]  # fmt: skip
    agent, provider, rec = make_agent(config, steps, tmp_path)
    result = agent.run("task")
    first = tool_results(provider.requests[1].messages)[0]
    assert first["is_error"] is True
    assert json.loads(first["content"])["error"]["code"] == "not_found"
    assert result.termination_reason == TerminationReason.COMPLETED
    assert result.summary["tool_calls"]["failed"] == 1
    assert result.summary["tool_calls"]["executed"] == 2


def test_rejected_tool_call_feedback_reaches_model(config, tmp_path) -> None:
    steps = [
        {"tool_calls": [
            call("t1", "read_file", path="../sibling/secret.txt"),
            call("t2", "run_shell", command="cat /etc/passwd"),
            {"id": "t3", "name": "read_file", "input": {"path": 42}},
            call("t4", "read_file", path="lib/outside_link.dart"),
        ]},
        {"stop_reason": "end_turn", "text": FINAL},
    ]  # fmt: skip
    agent, provider, rec = make_agent(config, steps, tmp_path)
    result = agent.run("task")
    results = tool_results(provider.requests[1].messages)
    codes = [json.loads(r["content"])["error"]["code"] for r in results]
    assert codes == ["path_traversal", "unknown_tool", "invalid_arguments", "symlink_not_allowed"]
    assert all(r["is_error"] for r in results)
    assert result.summary["tool_calls"]["executed"] == 0
    assert result.summary["tool_calls"]["rejected"] == 4
    assert result.summary["tool_calls"]["rejected_by_reason"] == {
        "policy:path_traversal": 1, "validation:unknown_tool": 1,
        "validation:invalid_arguments": 1, "policy:symlink_not_allowed": 1,
    }  # fmt: skip
    assert events_of(rec, "tool_execution_started") == []
    # No out-of-scope content in anything sent to the model.
    blob = json.dumps(provider.requests[-1].messages, default=str)
    assert OUTSIDE not in blob and SECRET not in blob


def test_transient_provider_failure_is_retried(config, tmp_path) -> None:
    steps = [
        {"error": {"kind": "transient", "message": "overloaded", "status": 529}},
        {"error": {"kind": "timeout", "message": "timed out"}},
        {"stop_reason": "end_turn", "text": FINAL},
    ]
    agent, provider, rec = make_agent(config, steps, tmp_path)
    result = agent.run("task")
    assert result.termination_reason == TerminationReason.COMPLETED
    assert result.summary["model_requests"] == 3
    assert result.summary["model_request_retries"] == 2
    assert result.summary["model_turns"] == 1
    assert len(events_of(rec, "model_request_retry")) == 2


def test_retries_are_bounded(config, tmp_path) -> None:
    steps = [{"error": {"kind": "transient", "message": "overloaded"}}] * 10
    agent, provider, rec = make_agent(config, steps, tmp_path)
    result = agent.run("task")
    assert result.termination_reason == TerminationReason.PROVIDER_ERROR
    assert result.summary["model_requests"] == config.agent.max_retries + 1


def test_fatal_provider_error_not_retried(config, tmp_path) -> None:
    steps = [
        {"error": {"kind": "fatal", "message": "HTTP 401 authentication_error", "status": 401}}
    ]
    agent, provider, rec = make_agent(config, steps, tmp_path)
    result = agent.run("task")
    assert result.termination_reason == TerminationReason.PROVIDER_ERROR
    assert result.summary["model_requests"] == 1


# ------------------------------------------------------------------ budgets


def test_maximum_step_enforcement(tmp_path, workspace) -> None:
    config = load_config(write_config(tmp_path, workspace["repo"], agent__max_steps=3))
    steps = [{"tool_calls": [call(f"t{i}", "list_files")]} for i in range(10)]
    agent, provider, rec = make_agent(config, steps, tmp_path)
    result = agent.run("task")
    assert result.termination_reason == TerminationReason.MAX_STEPS_EXCEEDED
    assert len(provider.requests) == 3
    assert events_of(rec, "budget_exceeded")[0]["limit"] == "max_steps"
    assert result.final_text is None


def test_maximum_tool_call_enforcement(tmp_path, workspace) -> None:
    config = load_config(write_config(tmp_path, workspace["repo"], agent__max_tool_calls=3))
    steps = [
        {"tool_calls": [call("a", "list_files"), call("b", "list_files")]},
        {"tool_calls": [call("c", "list_files"), call("d", "list_files")]},
        {"stop_reason": "end_turn", "text": FINAL},
    ]  # fmt: skip
    agent, provider, rec = make_agent(config, steps, tmp_path)
    result = agent.run("task")
    assert result.termination_reason == TerminationReason.MAX_TOOL_CALLS_EXCEEDED
    tc = result.summary["tool_calls"]
    assert (tc["proposed"], tc["executed"], tc["rejected"]) == (4, 2, 2)
    assert tc["rejected_by_reason"] == {"budget:max_tool_calls": 2}
    assert len(provider.requests) == 2  # no request after the budget is exhausted


def test_token_budget_termination_from_reported_usage(tmp_path, workspace) -> None:
    config = load_config(write_config(tmp_path, workspace["repo"], agent__max_total_tokens=5000,
                                      agent__max_output_tokens_per_request=1000))  # fmt: skip
    steps = [
        {"tool_calls": [call("a", "list_files")], "usage": {"input_tokens": 4500, "output_tokens": 600}},
        {"stop_reason": "end_turn", "text": FINAL},
    ]  # fmt: skip
    agent, provider, rec = make_agent(config, steps, tmp_path)
    result = agent.run("task")
    assert result.termination_reason == TerminationReason.TOKEN_BUDGET_EXCEEDED
    assert len(provider.requests) == 1
    assert result.summary["tokens"]["input"] == 4500
    assert result.summary["tokens"]["source"] == "mock_scripted"
    assert result.summary["tool_calls"]["rejected_by_reason"] == {"budget:max_total_tokens": 1}


def test_token_budget_pre_request_projection(tmp_path, workspace) -> None:
    config = load_config(write_config(tmp_path, workspace["repo"], agent__max_total_tokens=6000,
                                      agent__max_output_tokens_per_request=1000))  # fmt: skip
    steps = [
        {"tool_calls": [call("a", "list_files")], "usage": {"input_tokens": 2000, "output_tokens": 100}},
        {"tool_calls": [call("b", "list_files")], "usage": {"input_tokens": 2600, "output_tokens": 100}},
        {"stop_reason": "end_turn", "text": FINAL},
    ]  # fmt: skip
    agent, provider, rec = make_agent(config, steps, tmp_path)
    result = agent.run("task")
    # After 2 turns: used 4800; projected next >= 4800 + ~2700 + 1000 > 6000 -> stop before call.
    assert result.termination_reason == TerminationReason.TOKEN_BUDGET_EXCEEDED
    assert len(provider.requests) == 2
    budget = events_of(rec, "budget_exceeded")[0]
    assert budget["measurement"] == "api_reported_so_far + estimated_next_request"


# ------------------------------------------------------------------ final response handling


def test_final_response_handling_variants(config, tmp_path) -> None:
    agent, *_ = make_agent(config, [{"stop_reason": "end_turn", "text": "   "}], tmp_path / "a")
    assert agent.run("t").termination_reason == TerminationReason.EMPTY_RESPONSE

    agent, *_ = make_agent(
        config, [{"stop_reason": "max_tokens", "text": "partial"}], tmp_path / "b"
    )
    r = agent.run("t")
    assert r.termination_reason == TerminationReason.OUTPUT_TRUNCATED and r.final_text == "partial"

    agent, *_ = make_agent(config, [{"stop_reason": "refusal"}], tmp_path / "c")
    assert agent.run("t").termination_reason == TerminationReason.MODEL_REFUSAL

    agent, *_ = make_agent(config, [{"stop_reason": "pause_turn", "text": "?"}], tmp_path / "d")
    assert agent.run("t").termination_reason == TerminationReason.UNEXPECTED_STOP_REASON


def test_truncated_tool_call_is_never_executed(config, tmp_path) -> None:
    steps = [
        {"stop_reason": "max_tokens", "tool_calls": [call("t1", "read_file", path="pubspec.yaml")]}
    ]
    agent, provider, rec = make_agent(config, steps, tmp_path)
    result = agent.run("task")
    assert result.termination_reason == TerminationReason.OUTPUT_TRUNCATED
    assert result.summary["tool_calls"]["executed"] == 0
    assert events_of(rec, "tool_execution_started") == []


def test_tool_definitions_are_frozen_across_turns(config, tmp_path) -> None:
    steps = [{"tool_calls": [call("a", "list_files")]}, {"stop_reason": "end_turn", "text": FINAL}]
    agent, provider, _ = make_agent(config, steps, tmp_path)
    agent.run("task")
    assert provider.requests[0].tools == provider.requests[1].tools
    assert provider.requests[0].system == provider.requests[1].system


def test_internal_error_is_recorded(config, tmp_path, monkeypatch) -> None:
    agent, provider, rec = make_agent(
        config, [{"stop_reason": "end_turn", "text": FINAL}], tmp_path
    )

    def boom(_request):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(provider, "complete", boom)
    result = agent.run("task")
    assert result.termination_reason == TerminationReason.INTERNAL_ERROR
    assert events_of(rec, "error_encountered")[0]["error_type"] == "RuntimeError"
    assert (tmp_path / "runs/test-run/summary.json").exists()


@pytest.mark.parametrize("task", ["", "   "])
def test_empty_task_rejected(config, tmp_path, task) -> None:
    agent, provider, _ = make_agent(config, [], tmp_path)
    result = agent.run(task)
    assert result.termination_reason == TerminationReason.INTERNAL_ERROR
    assert provider.requests == []
