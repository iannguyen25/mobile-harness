"""Review #001 round 2: targeted experiments. Each case prints exactly one JSON object.

Each case declares, BEFORE it runs, the hypothesis it can falsify (see HYPOTHESES in run_cases.py).
Synthetic temporary repositories only; no network (provider cases use httpx2.MockTransport).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from repro import _agent, out, registry, tmp_repo  # noqa: E402


def _exec(reg, name, args):
    """Run validate/authorize/execute and return (model payload str, trace_meta)."""
    v = reg.validate(name, args)
    d = reg.authorize(v)
    r = reg.execute(v, d)
    return r.to_model_payload(), r.trace_meta


# ---------------------------------------------------------------- N1 (direct trace evidence)


def n1_trace_counter():
    """Agent run, rg backend, Latin-1 file: what does events.jsonl say about the drop?"""
    from harness.policy import AccessPolicy
    from harness.providers.mock import MockProvider
    from harness.tools import ToolContext, ToolRegistry

    root = tmp_repo()
    (root / "lib" / "latin1.dart").write_bytes("// caf\xe9 NEEDLE\n".encode("latin-1"))
    tmp = Path(tempfile.mkdtemp())
    provider = MockProvider(
        [
            {"tool_calls": [{"id": "t1", "name": "search_code", "input": {"query": "NEEDLE"}}]},
            {"stop_reason": "end_turn", "text": "done"},
        ]
    )
    agent, _ = _agent(root, provider, tmp, transmission_authorized=True)
    agent.registry = ToolRegistry.default(
        ToolContext(AccessPolicy(root), agent.config.tools), "ripgrep"
    )
    result = agent.run("t")
    events = [json.loads(x) for x in (result.run_dir / "events.jsonl").read_text().splitlines()]
    done = [e for e in events if e["event_type"] == "tool_execution_completed"][0]
    policy_denials = [
        e for e in events if e["event_type"] == "tool_authorization_evaluated" and not e["allowed"]
    ]
    rg = shutil.which("rg")
    raw = subprocess.run(
        [rg, "--json", "--no-config", "-e", "NEEDLE", "--", str(root / "lib")],
        capture_output=True,
        text=True,
    ).stdout
    match = [json.loads(x) for x in raw.splitlines() if '"type":"match"' in x][0]
    out(
        trace_meta=done["meta"],
        policy_denial_events=len(policy_denials),
        model_payload_returned=json.loads(
            provider.requests[1].messages[-1]["content"][0]["content"]
        )["returned"],
        raw_rg_lines_field_keys=sorted(match["data"]["lines"].keys()),
    )


# ---------------------------------------------------------------- N2 (admission vs exposure)


def n2_payload_exposure():
    root = tmp_repo()
    # NUL beyond the 8 KiB sample, on a SHORT line so line clipping cannot hide it.
    body = b"head NEEDLE\n" + (b"x" * 60 + b"\n") * 200 + b"tail\x00NEEDLE\n"
    (root / "lib" / "late.txt").write_bytes(body)
    res = {"file_bytes": len(body), "nul_offset": body.index(b"\x00")}
    for backend in ("python", "ripgrep"):
        reg = registry(root, backend, max_file_size_kb=256)
        payload, _ = _exec(reg, "search_code", {"query": "NEEDLE", "path": "lib"})
        p = json.loads(payload)
        res[f"search_{backend}"] = {
            "matches": [m["line"] for m in p["matches"]],
            "nul_in_returned_text": any("\x00" in m["text"] for m in p["matches"]),
            "payload_has_json_nul_escape": "\\u0000" in payload,
        }
    payload, _ = _exec(registry(root), "read_file", {"path": "lib/late.txt"})
    p = json.loads(payload)
    res["read_file"] = {
        "ok": p["ok"],
        "nul_in_content": "\x00" in p.get("content", ""),
        "payload_has_json_nul_escape": "\\u0000" in payload,
    }
    out(**res)


def rg_nul_beyond_buffer():
    """Is rg's binary suppression itself conditional on where the NUL is? (falsification)"""
    root = tmp_repo()
    res = {}
    for offset_kb in (20, 100, 200):
        f = root / "lib" / f"nul_{offset_kb}k.txt"
        f.write_bytes(b"NEEDLE first line\n" + (b"y" * 63 + b"\n") * (offset_kb * 16) + b"\x00\n")
        for backend in ("python", "ripgrep"):
            payload, _ = _exec(
                registry(root, backend, max_file_size_kb=256),
                "search_code",
                {"query": "NEEDLE", "path": f"lib/{f.name}"},
            )
            res[f"{offset_kb}k_explicit_{backend}"] = json.loads(payload)["returned"]
        sub = root / f"d{offset_kb}"
        sub.mkdir()
        shutil.copy(f, sub / f.name)
        for backend in ("python", "ripgrep"):
            payload, _ = _exec(
                registry(root, backend, max_file_size_kb=256),
                "search_code",
                {"query": "NEEDLE", "path": sub.name},
            )
            res[f"{offset_kb}k_dirwalk_{backend}"] = json.loads(payload)["returned"]
    out(**res)


# ---------------------------------------------------------------- HARNESS-006 via real adapter


def adapter_end_turn_with_tool_use():
    """Does the real AnthropicProvider path filter an end_turn response that carries tool_use?"""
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
                    "id": "toolu_X",
                    "name": "read_file",
                    "input": {"path": "lib/a.dart"},
                }
            ],
            "stop_reason": "end_turn",
        },
        {"content": [{"type": "text", "text": "done"}], "stop_reason": "end_turn"},
    ]
    seen = []

    def handler(request):
        seen.append(1)
        return httpx2.Response(
            200,
            json={
                "id": f"msg_{len(seen)}",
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
    agent, rec = _agent(
        tmp_repo(), provider, Path(tempfile.mkdtemp()), transmission_authorized=True
    )
    result = agent.run("t")
    started = [e for e in rec.events if e["event_type"] == "tool_execution_started"]
    out(
        termination=str(result.termination_reason),
        tools_started=len(started),
        http_requests=len(seen),
    )


# ---------------------------------------------------------------- HARNESS-004


INPUTS = [
    ("read_file", {"path": "lib/a.dart", "start_line": 1}),
    ("read_file", {"path": "lib/a.dart", "start_line": "1"}),
    ("read_file", {"path": "lib/a.dart", "start_line": 1.0}),
    ("read_file", {"path": "lib/a.dart", "start_line": 1.5}),
    ("read_file", {"path": "lib/a.dart", "start_line": True}),
    ("read_file", {"path": "lib/a.dart", "end_line": None}),
    ("read_file", {"path": "lib/a.dart", "start_line": 5, "end_line": 2}),
    ("read_file", {"path": "lib/a.dart", "start_line": 0}),
    ("search_code", {"query": "A", "regex": "true"}),
    ("search_code", {"query": "A", "regex": 1}),
    ("search_code", {"query": "A", "regex": "yes"}),
    ("search_code", {"query": "A", "file_extension": "dart\n"}),
    ("search_code", {"query": "A", "max_results": "10"}),
    ("list_files", {"path": "lib", "max_depth": 2.0}),
    ("list_files", {"path": "lib", "unknown": 1}),
]


def validation_semantics():
    """Lax Pydantic vs strict Pydantic vs JSON Schema (Draft 2020-12) over the advertised schema."""
    import jsonschema
    from pydantic import ConfigDict, ValidationError

    reg = registry(tmp_repo())
    schemas = {s["name"]: s["input_schema"] for s in reg.api_schemas()}
    rows = []
    for tool, args in INPUTS:
        model = reg._tools[tool].args_model
        strict_model = type(
            f"Strict{model.__name__}",
            (model,),
            {"model_config": ConfigDict(extra="forbid", frozen=True, strict=True)},
        )
        verdict = {}
        for label, m in (("pydantic_lax", model), ("pydantic_strict", strict_model)):
            try:
                m.model_validate(args)
                verdict[label] = "accept"
            except ValidationError:
                verdict[label] = "reject"
        try:
            jsonschema.Draft202012Validator(
                schemas[tool], format_checker=jsonschema.FormatChecker()
            ).validate(args)
            verdict["json_schema"] = "accept"
        except jsonschema.ValidationError:
            verdict["json_schema"] = "reject"
        rows.append({"tool": tool, "args": args, **verdict})
    disagreements = [
        r for r in rows if len({r["pydantic_lax"], r["pydantic_strict"], r["json_schema"]}) > 1
    ]
    out(
        rows=rows,
        n=len(rows),
        n_disagreements=len(disagreements),
        jsonschema_version=jsonschema.__version__,
    )


def trace_preserves_raw_arguments():
    """Can coercion be measured offline from existing traces (no runtime change)?"""
    from harness.providers.mock import MockProvider

    provider = MockProvider(
        [
            {
                "tool_calls": [
                    {
                        "id": "t1",
                        "name": "read_file",
                        "input": {"path": "lib/a.dart", "start_line": "1"},
                    },
                    {"id": "t2", "name": "search_code", "input": {"query": "A", "regex": 1}},
                ]
            },
            {"stop_reason": "end_turn", "text": "done"},
        ]
    )
    agent, _ = _agent(tmp_repo(), provider, Path(tempfile.mkdtemp()), transmission_authorized=True)
    result = agent.run("t")
    events = [json.loads(x) for x in (result.run_dir / "events.jsonl").read_text().splitlines()]
    proposed = [e["arguments"] for e in events if e["event_type"] == "tool_call_proposed"]
    statuses = [e["status"] for e in events if e["event_type"] == "tool_execution_completed"]
    run_started = [e for e in events if e["event_type"] == "run_started"][0]
    out(
        proposed_arguments_in_trace=proposed,
        python_types=[{k: type(v).__name__ for k, v in a.items()} for a in proposed],
        executed_statuses=statuses,
        tool_schema_hash_in_trace="tool_schema_sha256" in run_started,
        harness_git_commit_in_trace=any("commit" in k for k in run_started),
    )


def adapter_unknown_stop_reason():
    """Does a stop_reason string unknown to the harness pass through the SDK and map to OTHER?"""
    import anthropic
    import httpx2

    from harness.providers.anthropic_provider import AnthropicProvider

    os.environ["ANTHROPIC_API_KEY"] = "test-dummy-key"
    os.environ.pop("ANTHROPIC_AUTH_TOKEN", None)
    os.environ.pop("ANTHROPIC_BASE_URL", None)

    def handler(request):
        return httpx2.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5-5",
                "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
                "content": [{"type": "text", "text": "partial"}],
                "stop_reason": "some_future_reason",
            },
        )

    client = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))
    provider = AnthropicProvider("claude-opus-5-5", 30, None, http_client=client)
    agent, _ = _agent(tmp_repo(), provider, Path(tempfile.mkdtemp()), transmission_authorized=True)
    result = agent.run("t")
    out(termination=str(result.termination_reason), detail=result.summary["termination_detail"])


def fixture_provenance():
    """What does the harness record today that could identify the fixture and the build?"""
    from harness import HARNESS_VERSION
    from harness.tracing.repo_info import repository_revision

    here = Path(__file__).resolve().parents[3]
    rev = repository_revision(here / "fixtures" / "synthetic_flutter_repo")
    out(harness_version=HARNESS_VERSION, repository_revision=rev)


CASES = {
    name: fn
    for name, fn in globals().items()
    if callable(fn)
    and fn.__module__ == __name__
    and not name.startswith("_")
    and name not in ("out", "registry", "tmp_repo")
}

if __name__ == "__main__":
    CASES[sys.argv[1]]()
