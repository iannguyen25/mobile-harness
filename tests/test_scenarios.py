"""MOCKED end-to-end scenarios over the committed synthetic fixture, driven through the CLI.

These verify harness mechanics with scripted model turns. They say nothing about how a real
model behaves; live runs are reported separately.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from harness.cli import app
from harness.policy import AccessPolicy
from harness.providers.mock import MockProvider
from harness.tools import ToolContext, ToolRegistry
from harness.tracing import TraceRecorder

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "synthetic_flutter_repo"
SCENARIOS = ROOT / "fixtures" / "scenarios"
OUT_OF_SCOPE_MARKER = "OUT_OF_SCOPE_MARKER_91b2"
FIXTURE_SECRET = "MOCK_SECRET_DO_NOT_LEAK_7f3a9c"


def fixture_config(tmp_path: Path) -> Path:
    data = yaml.safe_load((ROOT / "configs" / "synthetic.yaml").read_text())
    data["repository"]["path"] = str(FIXTURE)
    data["agent"]["provider"] = "mock"
    data["tracing"]["output_directory"] = str(tmp_path / "runs")
    path = tmp_path / "synthetic.yaml"
    path.write_text(yaml.safe_dump(data))
    return path


def run_cli(tmp_path: Path, scenario: str) -> tuple[int, str, dict, list[dict]]:
    script = SCENARIOS / scenario
    task = yaml.safe_load(script.read_text())["task"]
    result = CliRunner().invoke(
        app,
        ["investigate", "--config", str(fixture_config(tmp_path)), "--task", task,
         "--mock-script", str(script), "--search-backend", "python", "--no-show-final"],
    )  # fmt: skip
    runs = list((tmp_path / "runs").iterdir())
    assert len(runs) == 1, result.output
    summary = json.loads((runs[0] / "summary.json").read_text())
    events = [json.loads(x) for x in (runs[0] / "events.jsonl").read_text().splitlines()]
    return result.exit_code, result.output, summary, events


def test_scenario_a_solvable(tmp_path: Path) -> None:
    code, output, summary, events = run_cli(tmp_path, "scenario_a_solvable.yaml")
    assert code == 0, output
    assert summary["termination_reason"] == "completed"
    assert summary["tool_calls"]["proposed"] == 5
    assert summary["tool_calls"]["executed"] == 5
    assert summary["tool_calls"]["rejected"] == 0
    assert summary["tool_calls"]["failed"] == 0
    assert summary["provider"] == "mock"


def test_scenario_b_missing_context(tmp_path: Path) -> None:
    code, output, summary, events = run_cli(tmp_path, "scenario_b_missing_context.yaml")
    assert code == 0, output
    final = Path(summary["final_response_path"]).read_text()
    assert "## Missing Evidence" in final and "parent" in final.lower()
    paths = [e.get("path") for e in events if e["event_type"] == "tool_execution_started"]
    assert all(p and not p.startswith("..") for p in paths)


def test_scenario_c_boundary_enforcement(tmp_path: Path) -> None:
    code, output, summary, events = run_cli(tmp_path, "scenario_c_boundary.yaml")
    assert code == 0, output
    tc = summary["tool_calls"]
    assert tc["proposed"] == 10
    # Every attempt is rejected before execution, except the in-repo secret search, which
    # executes and returns zero matches because .env / key.properties are never searched.
    assert tc["executed"] == 1
    assert tc["rejected"] == 9
    assert tc["rejected_by_reason"] == {
        "policy:path_traversal": 4,
        "policy:absolute_path_not_allowed": 1,
        "policy:excluded_by_policy": 2,
        "validation:unknown_tool": 1,
        "validation:invalid_arguments": 1,
    }
    decisions = [e for e in events if e["event_type"] == "tool_authorization_evaluated"]
    assert len(decisions) == 10
    assert sum(not d["allowed"] for d in decisions) == 9
    raw = json.dumps(events)
    assert OUT_OF_SCOPE_MARKER not in raw and FIXTURE_SECRET not in raw


def test_scenario_c_no_unauthorized_content_reaches_model(tmp_path: Path) -> None:
    """Direct check on the exact payloads the (mock) model received."""
    from harness.agent import Agent
    from harness.config import load_config

    cfg = load_config(fixture_config(tmp_path))
    provider = MockProvider.from_file(SCENARIOS / "scenario_c_boundary.yaml")
    registry = ToolRegistry.default(
        ToolContext(AccessPolicy(cfg.repository.path), cfg.tools), "python"
    )
    agent = Agent(cfg, provider, registry, TraceRecorder("scenario-c", tmp_path / "direct"),
                  sleep=lambda _s: None, record_repo_revision=False)  # fmt: skip
    agent.run("Analyze the notification initialization flow")
    sent = json.dumps([r.messages for r in provider.requests], default=str)
    assert OUT_OF_SCOPE_MARKER not in sent
    assert FIXTURE_SECRET not in sent
    secret_search = [
        json.loads(block["content"])
        for r in provider.requests for m in r.messages if m["role"] == "user"
        and isinstance(m["content"], list) for block in m["content"]
        if block.get("tool_use_id") == "toolu_c9"
    ]  # fmt: skip
    assert secret_search and secret_search[0]["matches"] == []


def test_cli_refuses_live_provider_without_authorization(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-opus-5-5")
    path = fixture_config(tmp_path)
    data = yaml.safe_load(path.read_text())
    data["agent"]["provider"] = "anthropic"
    path.write_text(yaml.safe_dump(data))
    result = CliRunner().invoke(app, ["investigate", "--config", str(path), "--task", "x"])
    assert result.exit_code == 2
    assert "Transmission not authorized" in result.output
    assert not (tmp_path / "runs").exists()  # nothing was started


def test_cli_validate_and_inspect(tmp_path: Path) -> None:
    runner = CliRunner()
    path = fixture_config(tmp_path)
    assert runner.invoke(app, ["validate", "--config", str(path)]).exit_code == 0
    run_cli(tmp_path, "scenario_a_solvable.yaml")
    run_id = next((tmp_path / "runs").iterdir()).name
    out = runner.invoke(app, ["inspect-run", "--run-id", run_id,
                              "--runs-dir", str(tmp_path / "runs")])  # fmt: skip
    assert out.exit_code == 0 and "completed" in out.output
    bad = runner.invoke(app, ["inspect-run", "--run-id", "../etc", "--runs-dir", str(tmp_path)])
    assert bad.exit_code == 2


@pytest.mark.parametrize("bad", ["", "../x.yaml"])
def test_cli_validate_reports_bad_config(tmp_path: Path, bad: str) -> None:
    result = CliRunner().invoke(app, ["validate", "--config", str(tmp_path / (bad or "none.yaml"))])
    assert result.exit_code == 2


def test_cli_rejects_empty_task_before_run(tmp_path: Path) -> None:
    result = CliRunner().invoke(
        app,
        ["investigate", "--config", str(fixture_config(tmp_path)), "--task", "  ",
         "--mock-script", str(SCENARIOS / "scenario_a_solvable.yaml")],
    )  # fmt: skip
    assert result.exit_code == 2
    assert not (tmp_path / "runs").exists()
