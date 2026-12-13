"""V0.1.1 regression tests for Independent Technical Review #001 (synthetic repositories only).

Where possible these tests assert on behaviour through APIs that already existed in v0.1.0, so
the same file can be run against the v0.1.0 build to show that it detects the original defects
(see reviews/001/REVIEW_RESPONSE_001.md, "before/after"). Harness modules introduced in v0.1.1
are imported inside the tests that need them.

Layers:
  - loop layer: scripted MockProvider responses (fault injection on response states)
  - adapter layer: the real AnthropicProvider + anthropic SDK over httpx2.MockTransport
    (no network; the transport encodes assumptions about API responses, it does not verify them)
"""

from __future__ import annotations

import hashlib
import json
import os
from importlib import metadata
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from conftest import write_config
from harness.agent import Agent
from harness.config import ConfigError, WorkspaceConfig, load_config
from harness.policy import AccessPolicy
from harness.providers.mock import MockProvider
from harness.tools import ToolContext, ToolRegistry
from harness.tools.search_code import find_ripgrep
from harness.tracing import TraceRecorder

ROOT = Path(__file__).resolve().parents[1]
HAS_RG = find_ripgrep() is not None
REQUIRE_RG = os.environ.get("HARNESS_REQUIRE_RG") == "1"
requires_ripgrep = [
    pytest.mark.requires_ripgrep,
    pytest.mark.skipif(not HAS_RG and not REQUIRE_RG, reason="ripgrep (rg) not installed"),
]


# ---------------------------------------------------------------------------- helpers


def call(id_: str, name: str, **inp: Any) -> dict[str, Any]:
    return {"id": id_, "name": name, "input": inp}


def build_agent(
    config: WorkspaceConfig,
    provider: Any,
    tmp_path: Path,
    *,
    authorized: bool | None = True,
    backend: str = "python",
    run_id: str = "r",
) -> tuple[Agent, TraceRecorder]:
    registry = ToolRegistry.default(
        ToolContext(AccessPolicy(config.repository.path), config.tools), backend
    )
    recorder = TraceRecorder(run_id, tmp_path / "runs")
    kwargs: dict[str, Any] = {"sleep": lambda _s: None, "record_repo_revision": False}
    if authorized is not None:
        kwargs["transmission_authorized"] = authorized
    return Agent(config, provider, registry, recorder, **kwargs), recorder


def events(recorder: TraceRecorder, event_type: str) -> list[dict[str, Any]]:
    return [e for e in recorder.events if e["event_type"] == event_type]


def invariant(summary: dict[str, Any]) -> bool:
    tc = summary["tool_calls"]
    return tc["proposed"] == tc["executed"] + tc["rejected"] + (tc.get("aborted") or 0)


@pytest.fixture
def sdk(monkeypatch: pytest.MonkeyPatch):
    """Factory for a real AnthropicProvider whose HTTP is answered by a local MockTransport."""
    import anthropic
    import httpx2

    from harness.providers.anthropic_provider import AnthropicProvider

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-dummy-key")
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)

    def make(replies: list[dict[str, Any]]) -> tuple[Any, list[dict[str, Any]]]:
        bodies: list[dict[str, Any]] = []

        def handler(request: httpx2.Request) -> httpx2.Response:
            bodies.append(json.loads(request.content))
            reply = replies[min(len(bodies), len(replies)) - 1]
            return httpx2.Response(200, json={
                "id": f"msg_{len(bodies)}", "type": "message", "role": "assistant",
                "model": "claude-opus-5-5", "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 5}, **reply,
            })  # fmt: skip

        client = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))
        return AnthropicProvider("claude-opus-5-5", 30, None, http_client=client), bodies

    return make


TEXT_REPLY = {"content": [{"type": "text", "text": "## Summary\nok"}], "stop_reason": "end_turn"}


# ---------------------------------------------------------------- HARNESS-003a transmission


def test_core_refuses_external_provider_without_authorization(config, tmp_path, sdk) -> None:
    provider, bodies = sdk([TEXT_REPLY])
    agent, rec = build_agent(config, provider, tmp_path, authorized=None)  # default: False
    result = agent.run("task")

    assert bodies == []  # nothing reached the (mock) network transport
    assert result.termination_reason.value == "transmission_not_authorized"
    assert result.summary["model_requests"] == 0
    assert not events(rec, "model_request_prepared")
    assert not events(rec, "context_constructed")
    errors = events(rec, "error_encountered")
    assert [e["stage"] for e in errors] == ["transmission_authorization"]


def test_provider_without_declaration_is_treated_as_external(config, tmp_path) -> None:
    class UndeclaredProvider:  # no transmits_externally attribute
        name = "custom"
        model = "custom-model"

        def __init__(self) -> None:
            self.calls: list[str] = []

        def prepare(self, request: Any) -> Any:
            self.calls.append("prepare")
            raise AssertionError("must not be called")

        def complete(self, *args: Any) -> Any:
            self.calls.append("complete")
            raise AssertionError("must not be called")

    provider = UndeclaredProvider()
    agent, _ = build_agent(config, provider, tmp_path, authorized=False)
    result = agent.run("task")
    assert provider.calls == []
    assert result.termination_reason.value == "transmission_not_authorized"


def test_explicitly_local_mock_provider_runs_without_authorization(config, tmp_path) -> None:
    provider = MockProvider([{"stop_reason": "end_turn", "text": "done"}])
    agent, _ = build_agent(config, provider, tmp_path, authorized=False)
    assert agent.run("task").termination_reason.value == "completed"
    assert len(provider.requests) == 1


def test_authorized_external_provider_sends_requests(config, tmp_path, sdk) -> None:
    provider, bodies = sdk([TEXT_REPLY])
    agent, _ = build_agent(config, provider, tmp_path, authorized=True)
    assert agent.run("task").termination_reason.value == "completed"
    assert len(bodies) == 1


# ---------------------------------------------------------------- HARNESS-006 response state


@pytest.mark.parametrize(
    ("stop", "expected"),
    [
        ("end_turn", "unexpected_stop_reason"),
        ("pause_turn", "unexpected_stop_reason"),
        ("some_future_reason", "unexpected_stop_reason"),
        ("refusal", "model_refusal"),
    ],
)
def test_loop_never_executes_tools_outside_tool_use(config, tmp_path, stop, expected) -> None:
    steps = [
        {"stop_reason": stop, "text": "t",
         "tool_calls": [call("t1", "read_file", path="pubspec.yaml"),
                        call("t2", "list_files", path="lib")]},
        {"stop_reason": "end_turn", "text": "should never be requested"},
    ]  # fmt: skip
    provider = MockProvider(steps)
    agent, rec = build_agent(config, provider, tmp_path)
    result = agent.run("task")

    assert not events(rec, "tool_execution_started")
    assert len(provider.requests) == 1  # no follow-up request with dangling tool_use
    assert result.termination_reason.value == expected
    tc = result.summary["tool_calls"]
    assert (tc["proposed"], tc["executed"], tc["rejected"]) == (2, 0, 2)
    assert tc["rejected_by_reason"] == {f"response_state:{stop}": 2}
    assert invariant(result.summary)


@pytest.mark.parametrize("stop", ["end_turn", "some_future_reason", "refusal"])
def test_adapter_path_never_executes_tools_outside_tool_use(config, tmp_path, sdk, stop) -> None:
    provider, bodies = sdk([
        {"content": [{"type": "tool_use", "id": "toolu_X", "name": "list_files",
                      "input": {"path": "lib"}}], "stop_reason": stop},
        TEXT_REPLY,
    ])  # fmt: skip
    agent, rec = build_agent(config, provider, tmp_path)
    result = agent.run("task")
    assert not events(rec, "tool_execution_started")
    assert len(bodies) == 1
    assert result.summary["tool_calls"]["rejected_by_reason"] == {f"response_state:{stop}": 1}


# ---------------------------------------------------------------- HARNESS-006 accounting


THREE_READS = [
    {"tool_calls": [call(f"t{i}", "read_file", path="pubspec.yaml") for i in (1, 2, 3)]},
    {"stop_reason": "end_turn", "text": "done"},
]


def test_interrupt_during_execution_is_accounted_as_aborted(config, tmp_path) -> None:
    agent, rec = build_agent(config, MockProvider(THREE_READS), tmp_path)
    real_execute = agent.registry.execute
    seen = {"n": 0}

    def interrupted_on_second(validated: Any, decision: Any) -> Any:
        seen["n"] += 1
        if seen["n"] == 2:
            raise KeyboardInterrupt
        return real_execute(validated, decision)

    agent.registry.execute = interrupted_on_second  # type: ignore[method-assign]
    result = agent.run("task")

    assert result.termination_reason.value == "interrupted"
    tc = result.summary["tool_calls"]
    assert (tc["proposed"], tc["executed"], tc["rejected"]) == (3, 1, 0)
    assert (tc.get("aborted"), tc.get("aborted_started"), tc.get("aborted_not_started")) == (
        2,
        1,
        1,
    )
    assert invariant(result.summary) and tc["accounting_invariant_holds"] is True
    aborted = events(rec, "tool_execution_aborted")
    assert [(e["tool_use_id"], e["started"]) for e in aborted] == [("t2", True), ("t3", False)]
    assert events(rec, "run_completed")[0]["accounting_invariant_holds"] is True


def test_internal_error_during_authorization_is_accounted_as_aborted(config, tmp_path) -> None:
    agent, rec = build_agent(config, MockProvider(THREE_READS), tmp_path)
    real_authorize = agent.registry.authorize
    seen = {"n": 0}

    def broken_on_second(validated: Any) -> Any:
        seen["n"] += 1
        if seen["n"] == 2:
            raise RuntimeError("simulated harness defect")
        return real_authorize(validated)

    agent.registry.authorize = broken_on_second  # type: ignore[method-assign]
    result = agent.run("task")

    assert result.termination_reason.value == "internal_error"
    tc = result.summary["tool_calls"]
    assert (tc["proposed"], tc["executed"], tc.get("aborted"), tc.get("aborted_not_started")) == (
        3, 1, 2, 2,
    )  # fmt: skip
    assert invariant(result.summary)
    assert [e["started"] for e in events(rec, "tool_execution_aborted")] == [False, False]


# ---------------------------------------------------------------- delivery evidence


def test_tool_result_ids_and_attempts_reference_the_prepared_request(config, tmp_path) -> None:
    steps = [
        {"tool_calls": [call("t1", "list_files", path="lib"),
                        call("t2", "read_file", path="pubspec.yaml")]},
        {"error": {"kind": "transient", "message": "overloaded", "status": 529}},
        {"stop_reason": "end_turn", "text": "done"},
    ]  # fmt: skip
    agent, rec = build_agent(config, MockProvider(steps), tmp_path)
    assert agent.run("task").termination_reason.value == "completed"

    prepared = events(rec, "model_request_prepared")
    assert [p["tool_result_ids"] for p in prepared] == [[], ["t1", "t2"]]
    assert [p["tool_result_count"] for p in prepared] == [0, 2]
    second = prepared[1]["seq"]
    attempts = [e for e in events(rec, "model_request_started") if e["iteration"] == 2]
    assert [(a["attempt"], a["prepared_seq"]) for a in attempts] == [(1, second), (2, second)]
    accepted = [e for e in events(rec, "model_response_received") if e["iteration"] == 2]
    assert [(a["attempt"], a["prepared_seq"]) for a in accepted] == [(2, second)]


def test_tool_result_ids_reflect_the_provider_payload_not_loop_state(config, tmp_path) -> None:
    from harness.providers import PreparedRequest

    class ReorderingProvider(MockProvider):
        """Provider whose outgoing payload differs from the loop's history (reversed results)."""

        def prepare(self, request: Any) -> PreparedRequest:
            prepared = super().prepare(request)
            messages = list(prepared.params["messages"])
            last = messages[-1]
            if last["role"] == "user" and isinstance(last["content"], list):
                messages[-1] = {"role": "user", "content": list(reversed(last["content"]))}
            return PreparedRequest(prepared.request, {**prepared.params, "messages": messages})

    steps = [
        {"tool_calls": [call("t1", "list_files", path="lib"),
                        call("t2", "read_file", path="pubspec.yaml")]},
        {"stop_reason": "end_turn", "text": "done"},
    ]  # fmt: skip
    agent, rec = build_agent(config, ReorderingProvider(steps), tmp_path)
    agent.run("task")
    assert events(rec, "model_request_prepared")[1]["tool_result_ids"] == ["t2", "t1"]


PROBE = "PROBE_MARKER_x9k2"


def test_marker_beyond_trace_truncation_is_observed(tmp_path, workspace) -> None:
    repo = workspace["repo"]
    filler = "".join(f"// filler line {i:02d} " + "x" * 40 + "\n" for i in range(30))
    (repo / "lib" / "probe.dart").write_text(filler + f"// {PROBE}\n", encoding="utf-8")
    cfg = load_config(write_config(
        tmp_path, repo, tracing__store_source_content=True,
        tracing__markers={"probe": PROBE, "absent": "NEVER_PRESENT_q1z"},
    ))  # fmt: skip
    steps = [
        {"tool_calls": [call("t1", "read_file", path="lib/probe.dart")]},
        {"stop_reason": "end_turn", "text": "done"},
    ]
    provider = MockProvider(steps)
    agent, rec = build_agent(cfg, provider, tmp_path)
    result = agent.run("task")

    sent = provider.requests[1].messages[-1]["content"][0]["content"]
    assert PROBE in sent and sent.index(PROBE) > 1000  # beyond the 500-char trace bound
    prepared = events(rec, "model_request_prepared")
    assert prepared[1]["markers_in_tool_results"] == {"t1": ["probe"]}
    assert prepared[1]["markers_in_other_content"] == []
    stored = events(rec, "tool_execution_completed")[0]["result_payload"]
    assert "chars truncated]" in stored and PROBE not in stored
    run_dir = result.run_dir
    for name in ("events.jsonl", "summary.json", "tool_schemas.json"):
        assert PROBE not in (run_dir / name).read_text(), name  # values are never stored
    assert events(rec, "run_started")[0]["marker_ids"] == ["absent", "probe"]


def test_marker_sources_are_distinguished(tmp_path, workspace) -> None:
    cfg = load_config(write_config(
        tmp_path, workspace["repo"],
        tracing__markers={"task": "TASKMARK_a1", "query": "QUERYMARK_b2"},
    ))  # fmt: skip
    steps = [
        # The marker sits in an argument the tool rejects without echoing its value.
        {"tool_calls": [call("t1", "read_file", path="pubspec.yaml", note="QUERYMARK_b2")]},
        {"stop_reason": "end_turn", "text": "done"},
    ]
    agent, rec = build_agent(cfg, MockProvider(steps), tmp_path)
    agent.run("Investigate TASKMARK_a1 please")

    first, second = events(rec, "model_request_prepared")
    assert first["markers_in_other_content"] == ["task"]
    assert first["markers_in_tool_results"] == {}
    assert second["markers_in_tool_results"] == {"t1": []}
    assert second["markers_in_other_content"] == ["query", "task"]  # sorted ids


def test_no_marker_fields_without_configured_markers(config, tmp_path) -> None:
    steps = [{"tool_calls": [call("t1", "list_files", path="lib")]},
             {"stop_reason": "end_turn", "text": "done"}]  # fmt: skip
    agent, rec = build_agent(config, MockProvider(steps), tmp_path)
    agent.run("task")
    for event in events(rec, "model_request_prepared"):
        assert "markers_in_tool_results" not in event
        assert "markers_in_other_content" not in event


@pytest.mark.parametrize(
    "markers",
    [{"Bad-Id": "x"}, {"ok": 'has "quote"'}, {"ok": "back\\slash"}, {"ok": ""}, {"ok": "tab\tx"}],
)
def test_invalid_marker_config_is_rejected_without_echoing_values(tmp_path, workspace, markers):
    path = write_config(tmp_path, workspace["repo"], tracing__markers=markers)
    with pytest.raises(ConfigError) as info:
        load_config(path)
    for value in markers.values():
        if len(value) > 2:
            assert value not in str(info.value)


# ---------------------------------------------------------------- provenance


def _independent_canonical_sha256(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_build_and_schema_provenance_is_recorded(config, tmp_path) -> None:
    provider = MockProvider([{"stop_reason": "end_turn", "text": "done"}])
    agent, rec = build_agent(config, provider, tmp_path)
    result = agent.run("task")
    started = events(rec, "run_started")[0]

    sent_tools = provider.requests[0].tools
    stored = json.loads((result.run_dir / "tool_schemas.json").read_text())["tools"]
    assert stored == sent_tools  # exactly what the provider received
    expected_hash = _independent_canonical_sha256(sent_tools)
    assert started["tool_schemas_sha256"] == result.summary["tool_schemas_sha256"] == expected_hash

    build = started["build"]
    assert build == result.summary["build"]
    assert build["harness_version"] == "0.1.1" == started["harness_version"]
    assert build["dependencies"]["anthropic"] == metadata.version("anthropic")
    assert build["dependencies"]["pydantic"] == metadata.version("pydantic")
    assert build["runtime"]["python"]
    if (ROOT / ".git").exists():
        assert build["git"]["available"] is True
        assert len(build["git"]["commit"]) == 40
        assert isinstance(build["git"]["build_dirty"], bool)
    assert started["search_backend_version"] is None  # python backend has no external binary


def test_schema_hash_is_stable_and_sensitive_to_descriptions(registry) -> None:
    from harness.provenance import canonical_sha256

    schemas = registry.api_schemas()
    assert canonical_sha256(schemas) == canonical_sha256(registry.api_schemas())
    changed = json.loads(json.dumps(schemas))
    changed[0]["description"] += " "
    assert canonical_sha256(changed) != canonical_sha256(schemas)


@pytest.mark.parametrize("backend", [pytest.param("ripgrep", marks=requires_ripgrep)])
def test_ripgrep_version_is_recorded(config, tmp_path, backend) -> None:
    provider = MockProvider([{"stop_reason": "end_turn", "text": "done"}])
    agent, rec = build_agent(config, provider, tmp_path, backend=backend)
    result = agent.run("task")
    version = events(rec, "run_started")[0]["search_backend_version"]
    assert version.startswith("ripgrep ") and version == result.summary["search_backend_version"]


# ---------------------------------------------------------------- HARNESS-007 task outcome


@pytest.mark.parametrize(
    ("steps", "reason"),
    [
        ([{"stop_reason": "end_turn", "text": "I don't know."}], "completed"),
        ([{"stop_reason": "end_turn", "text": ""}], "empty_response"),
    ],
)
def test_task_outcome_is_never_inferred_from_termination(config, tmp_path, steps, reason) -> None:
    agent, rec = build_agent(config, MockProvider(steps), tmp_path)
    result = agent.run("task")
    assert result.termination_reason.value == reason
    assert result.summary["task_outcome"] == "not_evaluated"
    assert "not an evaluation" in result.summary["termination_semantics"]
    assert events(rec, "run_completed")[0]["task_outcome"] == "not_evaluated"


def test_cli_labels_loop_termination_and_task_outcome(tmp_path) -> None:
    data = yaml.safe_load((ROOT / "configs" / "synthetic.yaml").read_text())
    data["repository"]["path"] = str(ROOT / "fixtures" / "synthetic_flutter_repo")
    data["agent"]["provider"] = "mock"
    data["tracing"]["output_directory"] = str(tmp_path / "runs")
    cfg = tmp_path / "c.yaml"
    cfg.write_text(yaml.safe_dump(data))
    script = ROOT / "fixtures" / "scenarios" / "scenario_a_solvable.yaml"
    out = CliRunner().invoke(
        __import__("harness.cli", fromlist=["app"]).app,
        ["investigate", "--config", str(cfg), "--task", "t", "--mock-script", str(script),
         "--search-backend", "python", "--no-show-final"],
    )  # fmt: skip
    assert out.exit_code == 0, out.output
    assert "loop termination" in out.output
    assert "not_evaluated" in out.output


# ---------------------------------------------------------------- N1 metric label


@pytest.mark.parametrize("backend", [pytest.param("ripgrep", marks=requires_ripgrep)])
def test_non_utf8_match_is_not_counted_as_policy_drop(workspace, tools_config, backend) -> None:
    repo = workspace["repo"]
    (repo / "lib" / "latin1.dart").write_bytes("// caf\xe9 NEEDLE_N1\n".encode("latin-1"))
    registry = ToolRegistry.default(ToolContext(AccessPolicy(repo), tools_config), backend)
    validated = registry.validate("search_code", {"query": "NEEDLE_N1"})
    decision = registry.authorize(validated)
    result = registry.execute(validated, decision)
    assert result.ok and result.data["returned"] == 0
    assert result.trace_meta["dropped_by_policy_recheck"] == 0
    assert result.trace_meta.get("dropped_non_utf8") == 1
