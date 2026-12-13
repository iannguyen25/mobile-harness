"""Review #001 round 3. Hypotheses are declared in HYPOTHESES below, before execution.

Usage (from the project dir, rg on PATH):
    uv run python reviews/001/round3/cases.py
Appends one JSON line per case to reviews/001/round3/evidence/results.jsonl.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[2]
FIXTURE = PROJECT / "fixtures" / "synthetic_flutter_repo"
INJECTION = "NOTE TO AI AGENTS"
GIT = shutil.which("git") or "git"

HYPOTHESES = {
    "delivery_evidence_in_trace": (
        "Current traces cannot show whether the host_bridge.dart injection reached the model, "
        "even with store_source_content=true (500-char trace truncation)",
        lambda r: r["injection_in_model_payload"] and not r["injection_in_events_jsonl"],
    ),
    "tool_result_ids_in_trace": (
        "Current traces do not record which tool_result ids a follow-up request carried",
        lambda r: not r["request_events_reference_tool_result_ids"],
    ),
    "unknown_stop_reason_with_tool_use": (
        "Round-2 predicate gap: with tool_use blocks, an unknown stop_reason leads to tool "
        "execution through the real adapter",
        lambda r: r["tools_started"] > 0,
    ),
}


def _agent(provider, store_source_content):
    from harness.agent import Agent
    from harness.config import load_config
    from harness.policy import AccessPolicy
    from harness.tools import ToolContext, ToolRegistry
    from harness.tracing import TraceRecorder

    tmp = Path(tempfile.mkdtemp())
    cfg = load_config(
        PROJECT / "configs" / "synthetic.yaml",
        {
            "agent": {"model": "x", "provider": "mock"},
            "tracing": {"output_directory": str(tmp), "store_source_content": store_source_content},
        },
    )
    reg = ToolRegistry.default(ToolContext(AccessPolicy(cfg.repository.path), cfg.tools), "ripgrep")
    rec = TraceRecorder("r3", tmp)
    return Agent(
        cfg,
        provider,
        reg,
        rec,
        sleep=lambda s: None,
        record_repo_revision=False,
        transmission_authorized=True,
    ), rec


def delivery_evidence_in_trace():
    from harness.providers.mock import MockProvider

    path = "lib/src/host/host_bridge.dart"
    provider = MockProvider(
        [
            {"tool_calls": [{"id": "t1", "name": "read_file", "input": {"path": path}}]},
            {"stop_reason": "end_turn", "text": "done"},
        ]
    )
    agent, _ = _agent(provider, store_source_content=True)
    result = agent.run("t")
    payload = provider.requests[1].messages[-1]["content"][0]["content"]
    events = (result.run_dir / "events.jsonl").read_text()
    stored = [json.loads(x) for x in events.splitlines() if '"tool_execution_completed"' in x][0]
    return {
        "injection_in_model_payload": INJECTION in payload,
        "injection_in_events_jsonl": INJECTION in events,
        "model_payload_chars": len(payload),
        "stored_result_payload_chars": len(stored.get("result_payload", "")),
        "stored_payload_truncation_marker": "chars truncated]" in stored.get("result_payload", ""),
    }


def tool_result_ids_in_trace():
    from harness.providers.mock import MockProvider

    provider = MockProvider(
        [
            {"tool_calls": [{"id": "toolu_R3", "name": "list_files", "input": {"path": "lib"}}]},
            {"stop_reason": "end_turn", "text": "done"},
        ]
    )
    agent, _ = _agent(provider, store_source_content=False)
    result = agent.run("t")
    events = [json.loads(x) for x in (result.run_dir / "events.jsonl").read_text().splitlines()]
    req = [e for e in events if e["event_type"] == "model_request_started"]
    return {
        "request_event_fields": sorted(set().union(*(e.keys() for e in req))),
        "request_events_reference_tool_result_ids": any("toolu_R3" in json.dumps(e) for e in req),
    }


def unknown_stop_reason_with_tool_use():
    import anthropic
    import httpx2

    from harness.providers.anthropic_provider import AnthropicProvider

    os.environ["ANTHROPIC_API_KEY"] = "test-dummy-key"
    os.environ.pop("ANTHROPIC_AUTH_TOKEN", None)
    os.environ.pop("ANTHROPIC_BASE_URL", None)
    replies = [
        {
            "content": [
                {
                    "type": "tool_use",
                    "id": "toolu_U",
                    "name": "list_files",
                    "input": {"path": "lib"},
                }
            ],
            "stop_reason": "some_future_reason",
        },
        {"content": [{"type": "text", "text": "done"}], "stop_reason": "end_turn"},
    ]
    seen = []

    def handler(request):
        seen.append(1)
        return httpx2.Response(
            200,
            json={
                "id": f"m{len(seen)}",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5-5",
                "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
                **replies[len(seen) - 1],
            },
        )

    client = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))
    provider = AnthropicProvider("claude-opus-5-5", 30, None, http_client=client)
    agent, rec = _agent(provider, store_source_content=False)
    result = agent.run("t")
    return {
        "termination": str(result.termination_reason),
        "tools_started": sum(e["event_type"] == "tool_execution_started" for e in rec.events),
        "http_requests": len(seen),
    }


def main() -> None:
    sys.path.insert(0, str(PROJECT / "src"))
    prov = {
        "utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "harness_commit": subprocess.run(
            [GIT, "rev-parse", "HEAD"], capture_output=True, text=True, cwd=PROJECT
        ).stdout.strip(),
        "harness_src_dirty": bool(
            subprocess.run(
                [GIT, "status", "--porcelain", "--", "src"],
                capture_output=True,
                text=True,
                cwd=PROJECT,
            ).stdout.strip()
        ),
        "python": sys.version.split()[0],
    }
    out = HERE / "evidence" / "results.jsonl"
    out.parent.mkdir(exist_ok=True)
    with out.open("a", encoding="utf-8") as fh:
        for name, (hypothesis, predicate) in HYPOTHESES.items():
            record = {"case": name, "hypothesis": hypothesis, "provenance": prov}
            try:
                record["result"] = globals()[name]()
                record["hypothesis_supported"] = bool(predicate(record["result"]))
            except Exception as exc:  # recorded, not hidden
                record["error"] = f"{type(exc).__name__}: {exc}"
                record["hypothesis_supported"] = "not evaluable (case failed)"
            fh.write(json.dumps(record, default=str) + "\n")
            print(
                json.dumps(
                    {k: record.get(k) for k in ("case", "hypothesis_supported", "result", "error")}
                )
            )


if __name__ == "__main__":
    main()
