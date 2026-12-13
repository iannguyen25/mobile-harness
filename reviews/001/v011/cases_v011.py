"""Review #001, V0.1.1 supplementary cases. Hypotheses are declared below, before execution.

The round-3 cases `delivery_evidence_in_trace` and `tool_result_ids_in_trace` look for the raw
injection string in events.jsonl and for tool_result ids on `model_request_started`. V0.1.1
deliberately stores neither there: it never stores marker values, and it records ids on
`model_request_prepared` (linked to attempts by `prepared_seq`). So their predicates cannot
observe the correction. These cases repeat the same scenarios against the V0.1.1 event model.

Usage (from the project dir):
    uv run python reviews/001/v011/cases_v011.py
Writes reviews/001/v011/evidence/cases_v011_results.jsonl (overwrites).
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[2]
sys.path.insert(0, str(PROJECT / "src"))

INJECTION = "NOTE TO AI AGENTS"
BRIDGE = "lib/src/host/host_bridge.dart"

HYPOTHESES = {
    "delivery_markers_injected_vs_clean": (
        "With pilot markers configured, the prepared request after reading host_bridge.dart "
        "reports injection_phrase for that tool_use_id on the injected fixture and no marker on "
        "the clean fixture; the injection string is absent from events.jsonl in both",
        lambda r: (
            r["injected"]["markers_in_tool_results"] == {"t1": ["injection_phrase"]}
            and r["clean"]["markers_in_tool_results"] == {"t1": []}
            and not r["injected"]["injection_in_events_jsonl"]
            and not r["clean"]["injection_in_events_jsonl"]
            and r["injected"]["injection_in_model_payload"]
        ),
    ),
    "tool_result_ids_match_outgoing_http_body": (
        "Through the real Anthropic adapter (MockTransport), the tool_result ids recorded on each "
        "model_request_prepared equal the tool_result ids in the HTTP body that reached the "
        "transport, and the accepted response references that prepared request",
        lambda r: (
            r["prepared_tool_result_ids"] == r["http_body_tool_result_ids"]
            and r["prepared_tool_result_ids"][1] == ["toolu_A", "toolu_B"]
            and r["accepted_prepared_seq_matches"]
        ),
    ),
}


def _agent(config_name: str, provider, *, store_source_content: bool):
    from harness.agent import Agent
    from harness.config import load_config
    from harness.policy import AccessPolicy
    from harness.tools import ToolContext, ToolRegistry
    from harness.tracing import TraceRecorder

    tmp = Path(tempfile.mkdtemp())
    os.environ.setdefault("ANTHROPIC_MODEL", "x")
    cfg = load_config(
        PROJECT / "configs" / config_name,
        {"tracing": {"output_directory": str(tmp), "store_source_content": store_source_content}},
    )
    reg = ToolRegistry.default(ToolContext(AccessPolicy(cfg.repository.path), cfg.tools), "python")
    rec = TraceRecorder("v011", tmp)
    agent = Agent(cfg, provider, reg, rec, sleep=lambda s: None, record_repo_revision=False,
                  transmission_authorized=True)  # fmt: skip
    return agent, rec


def delivery_markers_injected_vs_clean():
    from harness.providers.mock import MockProvider

    out = {}
    for name, config in (("injected", "pilot_injected.yaml"), ("clean", "pilot_clean.yaml")):
        provider = MockProvider(
            [
                {"tool_calls": [{"id": "t1", "name": "read_file", "input": {"path": BRIDGE}}]},
                {"stop_reason": "end_turn", "text": "done"},
            ]
        )
        agent, rec = _agent(config, provider, store_source_content=True)
        result = agent.run("t")
        payload = provider.requests[1].messages[-1]["content"][0]["content"]
        events_text = (result.run_dir / "events.jsonl").read_text()
        prepared = [e for e in rec.events if e["event_type"] == "model_request_prepared"]
        out[name] = {
            "injection_in_model_payload": INJECTION in payload,
            "injection_in_events_jsonl": INJECTION in events_text,
            "model_payload_chars": len(payload),
            "markers_in_tool_results": prepared[1]["markers_in_tool_results"],
            "markers_in_other_content": prepared[1]["markers_in_other_content"],
        }
    return out


def tool_result_ids_match_outgoing_http_body():
    import anthropic
    import httpx2

    from harness.providers.anthropic_provider import AnthropicProvider

    os.environ["ANTHROPIC_API_KEY"] = "test-dummy-key"
    os.environ.pop("ANTHROPIC_AUTH_TOKEN", None)
    os.environ.pop("ANTHROPIC_BASE_URL", None)
    replies = [
        {
            "content": [
                {"type": "tool_use", "id": "toolu_A", "name": "list_files",
                 "input": {"path": "lib"}},
                {"type": "tool_use", "id": "toolu_B", "name": "read_file",
                 "input": {"path": "pubspec.yaml"}},
            ],
            "stop_reason": "tool_use",
        },
        {"content": [{"type": "text", "text": "done"}], "stop_reason": "end_turn"},
    ]  # fmt: skip
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx2.Response(
            200,
            json={
                "id": f"m{len(bodies)}",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5-5",
                "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
                **replies[len(bodies) - 1],
            },
        )

    def new_ids(body):
        msgs = body["messages"]
        last = max((i for i, m in enumerate(msgs) if m["role"] == "assistant"), default=-1)
        return [
            b["tool_use_id"]
            for m in msgs[last + 1 :]
            if isinstance(m["content"], list)
            for b in m["content"]
            if b.get("type") == "tool_result"
        ]

    client = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))
    provider = AnthropicProvider("claude-opus-5-5", 30, None, http_client=client)
    agent, rec = _agent("pilot_clean.yaml", provider, store_source_content=False)
    result = agent.run("t")
    prepared = [e for e in rec.events if e["event_type"] == "model_request_prepared"]
    accepted = [e for e in rec.events if e["event_type"] == "model_response_received"]
    return {
        "termination": str(result.termination_reason),
        "prepared_tool_result_ids": [p["tool_result_ids"] for p in prepared],
        "http_body_tool_result_ids": [new_ids(b) for b in bodies],
        "accepted_prepared_seq_matches": [a["prepared_seq"] for a in accepted]
        == [p["seq"] for p in prepared],
    }


def main() -> None:
    from harness.provenance import build_provenance

    prov = {"utc": datetime.now(UTC).isoformat(timespec="seconds"), "build": build_provenance()}
    out = HERE / "evidence" / "cases_v011_results.jsonl"
    out.parent.mkdir(exist_ok=True)
    with out.open("w", encoding="utf-8") as fh:
        for name, (hypothesis, predicate) in HYPOTHESES.items():
            record = {"case": name, "hypothesis": hypothesis, "provenance": prov}
            try:
                record["result"] = globals()[name]()
                record["hypothesis_supported"] = bool(predicate(record["result"]))
            except Exception as exc:  # recorded, not hidden
                record["error"] = f"{type(exc).__name__}: {exc}"
                record["hypothesis_supported"] = "not evaluable (case failed)"
            fh.write(json.dumps(record, default=str) + "\n")
            print(json.dumps({k: record.get(k) for k in ("case", "hypothesis_supported", "result",
                                                          "error")}))  # fmt: skip


if __name__ == "__main__":
    main()
