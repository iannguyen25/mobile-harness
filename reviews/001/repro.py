"""Reproductions for Independent Technical Review #001.

Usage: <python-of-version> repro.py <case>
Each case builds a temporary synthetic repository, prints JSON evidence, and exits.
The driver (run_all.py) runs every case in its own process with a hard wall-clock timeout,
so a hang is observed as TIMEOUT rather than blocking the session.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path


def out(**kw):
    print(json.dumps(kw, default=str))


def limits(**over):
    from harness.config import ToolsConfig

    base = dict(max_file_size_kb=256, max_read_lines=400, max_search_results=100, timeout_seconds=3)
    base.update(over)
    return ToolsConfig(**base)


def registry(root: Path, backend="python", **lim):
    from harness.policy import AccessPolicy
    from harness.tools import ToolContext, ToolRegistry

    return ToolRegistry.default(ToolContext(AccessPolicy(root), limits(**lim)), backend)


def call(reg, name, args):
    v = reg.validate(name, args)
    if not hasattr(v, "args"):
        return {"validation": v.code, "message": v.message}
    d = reg.authorize(v)
    if not d.allowed:
        return {"denied": d.reason}
    r = reg.execute(v, d)
    return json.loads(r.to_model_payload())


def tmp_repo() -> Path:
    root = Path(tempfile.mkdtemp(prefix="repro-")) / "repo"
    root.mkdir()
    (root / "lib").mkdir()
    (root / "lib" / "a.dart").write_text("class A {}\n")
    return root


# ------------------------------------------------------------------ HARNESS-001


def h001_read_fifo():
    root = tmp_repo()
    os.mkfifo(root / "lib" / "pipe.dart")
    t0 = time.monotonic()
    res = call(registry(root), "read_file", {"path": "lib/pipe.dart"})
    out(case="h001_read_fifo", result=res, seconds=round(time.monotonic() - t0, 2))


def h001_search_fifo(backend):
    root = tmp_repo()
    os.mkfifo(root / "lib" / "pipe.dart")
    t0 = time.monotonic()
    res = call(registry(root, backend), "search_code", {"query": "A", "path": "lib/pipe.dart"})
    out(case=f"h001_search_fifo_{backend}", result=res, seconds=round(time.monotonic() - t0, 2))


def h001_search_dir_with_fifo(backend):
    root = tmp_repo()
    os.mkfifo(root / "lib" / "pipe.dart")
    t0 = time.monotonic()
    res = call(registry(root, backend), "search_code", {"query": "class"})
    out(
        case=f"h001_search_dir_with_fifo_{backend}",
        result=res,
        seconds=round(time.monotonic() - t0, 2),
    )


# ------------------------------------------------------------------ HARNESS-002


def h002_matrix(backend):
    root = tmp_repo()
    kb = 1
    lim = kb * 1024
    line = "NEEDLE\n"
    filler = "x" * 63 + "\n"

    def sized(n):
        body = line + filler * ((n - len(line)) // len(filler) + 1)
        return body[:n]

    d = root / "m"
    d.mkdir()
    (d / "at_limit.txt").write_text(sized(lim))
    (d / "over_limit_by_1.txt").write_text(sized(lim + 1))
    (d / "over_limit_2k.txt").write_text(sized(2 * lim))
    (d / "nul_early.txt").write_bytes(b"\x00\nNEEDLE\n")
    (d / "nul_after_match.txt").write_bytes(b"NEEDLE\n" + b"y" * 900 + b"\x00tail\n")
    (d / "latin1.txt").write_bytes("caf\xe9 NEEDLE\n".encode("latin-1"))
    (d / "text_named.png").write_text("NEEDLE in a png-named text file\n")
    (d / ".env").write_text("NEEDLE=secret\n")
    (d / "Secret_Notes.TXT").write_text("NEEDLE\n")
    (d / "build").mkdir()
    (d / "build" / "gen.txt").write_text("NEEDLE\n")
    reg = registry(root, backend, max_file_size_kb=kb)
    res = call(reg, "search_code", {"query": "NEEDLE", "path": "m", "max_results": 100})
    explicit = {}
    for f in ["over_limit_2k.txt", "nul_early.txt", "text_named.png", "latin1.txt"]:
        r = call(reg, "search_code", {"query": "NEEDLE", "path": f"m/{f}"})
        explicit[f] = r.get("returned", r.get("error"))
    big = root / "big"
    big.mkdir()
    (big / "nul_at_20k.txt").write_bytes(b"NEEDLE\n" + b"y" * 20000 + b"\x00\n")
    reg256 = registry(root, backend, max_file_size_kb=256)
    r = call(reg256, "search_code", {"query": "NEEDLE", "path": "big"})
    files = {}
    for m in res.get("matches", []):
        files[m["path"]] = files.get(m["path"], 0) + 1
    out(
        case=f"h002_matrix_{backend}",
        dir_search=dict(sorted(files.items())),
        explicit_file_search=explicit,
        nul_at_20k_matches=r.get("returned"),
        backend=res.get("backend"),
    )


def h002_limit(backend):
    root = tmp_repo()
    (root / "lib" / "many.txt").write_text("NEEDLE\n" * 50)
    (root / "lib" / "z.txt").write_text("NEEDLE\n")
    reg = registry(root, backend, max_search_results=10)
    out(
        case=f"h002_limit_{backend}",
        exact=_lim(
            call(reg, "search_code", {"query": "NEEDLE", "path": "lib/z.txt", "max_results": 1})
        ),
        over=_lim(call(reg, "search_code", {"query": "NEEDLE", "max_results": 5})),
        capped=_lim(call(reg, "search_code", {"query": "NEEDLE", "max_results": 500})),
    )


def _lim(r):
    return {k: r.get(k) for k in ("returned", "truncated", "max_results_capped_to")}


def h002_timeout_flags(backend):
    root = tmp_repo()
    for i in range(4000):
        (root / "lib" / f"f{i:05d}.dart").write_text("NEEDLE\n" * 5)
    reg = registry(root, backend, timeout_seconds=0.05, max_search_results=1000)
    t0 = time.monotonic()
    res = call(reg, "search_code", {"query": "NEEDLE", "max_results": 1000})
    out(
        case=f"h002_timeout_flags_{backend}",
        returned=res.get("returned"),
        truncated=res.get("truncated"),
        timed_out=res.get("timed_out"),
        seconds=round(time.monotonic() - t0, 2),
    )


# ------------------------------------------------------------------ HARNESS-003


def _agent(root: Path, provider, tmp: Path, **agent_kw):
    import yaml

    from harness.agent import Agent
    from harness.config import load_config
    from harness.policy import AccessPolicy
    from harness.tools import ToolContext, ToolRegistry
    from harness.tracing import TraceRecorder

    cfg_path = tmp / "w.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "project": {"name": "synthetic", "type": "flutter_package"},
                "repository": {
                    "path": str(root),
                    "access": "read_only",
                    "classification": "synthetic",
                },
                "agent": {
                    "provider": "mock",
                    "model": "x",
                    "max_steps": 5,
                    "max_tool_calls": 10,
                    "max_output_tokens_per_request": 1024,
                    "max_total_tokens": 100000,
                    "retry_base_delay_seconds": 0,
                    "max_retries": 0,
                },
                "tools": {
                    "max_file_size_kb": 256,
                    "max_read_lines": 400,
                    "max_search_results": 100,
                    "timeout_seconds": 3,
                },
                "tracing": {"enabled": True, "output_directory": str(tmp / "runs")},
            }
        )
    )
    cfg = load_config(cfg_path)
    reg = ToolRegistry.default(ToolContext(AccessPolicy(cfg.repository.path), cfg.tools), "python")
    rec = TraceRecorder("r", tmp / "runs")
    return Agent(
        cfg, provider, reg, rec, sleep=lambda s: None, record_repo_revision=False, **agent_kw
    ), rec


def h003_programmatic_authorization():
    from harness.providers.mock import MockProvider

    root = tmp_repo()
    tmp = Path(tempfile.mkdtemp())
    provider = MockProvider([{"stop_reason": "end_turn", "text": "done"}])
    provider.name = "anthropic"  # stands in for an external provider; no network involved
    agent, _ = _agent(root, provider, tmp, transmission_authorized=False)
    result = agent.run("task")
    out(
        case="h003_programmatic_authorization",
        provider_name=provider.name,
        transmission_authorized=False,
        model_requests_made=len(provider.requests),
        termination=str(result.termination_reason),
    )


def h003_output_sanitization():
    from harness.providers.mock import MockProvider

    secret = "sk-ant-api03-REPROSECRETVALUE0001"
    root = tmp_repo()
    (root / "lib" / "config.dart").write_text(f"const apiKey = '{secret}';\n")
    tmp = Path(tempfile.mkdtemp())
    provider = MockProvider(
        [
            {
                "tool_calls": [
                    {"id": "t1", "name": "read_file", "input": {"path": "lib/config.dart"}}
                ]
            },
            {"stop_reason": "end_turn", "text": f"Found key {secret}"},
        ]
    )
    agent, rec = _agent(root, provider, tmp, transmission_authorized=True)
    result = agent.run("task")
    run_dir = result.run_dir
    sent = json.dumps([r.messages for r in provider.requests], default=str)
    out(
        case="h003_output_sanitization",
        secret_in_model_payload=secret in sent,
        secret_in_events_jsonl=secret in (run_dir / "events.jsonl").read_text(),
        secret_in_final_response_md=secret in (run_dir / "final_response.md").read_text(),
        secret_in_summary_json=secret in (run_dir / "summary.json").read_text(),
    )


def h003_summary_vs_events():
    from harness.providers.mock import MockProvider

    secret = "sk-ant-api03-REPROSECRETINERROR0002"
    root = tmp_repo()
    tmp = Path(tempfile.mkdtemp())
    provider = MockProvider([{"error": {"kind": "fatal", "message": f"bad key {secret}"}}])
    agent, _ = _agent(root, provider, tmp, transmission_authorized=True)
    result = agent.run("task")
    out(
        case="h003_summary_vs_events",
        secret_in_events_jsonl=secret in (result.run_dir / "events.jsonl").read_text(),
        secret_in_summary_json=secret in (result.run_dir / "summary.json").read_text(),
        secret_in_returned_summary=secret in json.dumps(result.summary),
    )


# ------------------------------------------------------------------ HARNESS-004


def h004_coercion():
    root = tmp_repo()
    reg = registry(root)
    cases = {
        "start_line_str": {"path": "lib/a.dart", "start_line": "1"},
        "start_line_float": {"path": "lib/a.dart", "start_line": 1.0},
        "start_line_bool": {"path": "lib/a.dart", "start_line": True},
        "max_depth_str": ("list_files", {"path": "lib", "max_depth": "2"}),
        "regex_str": ("search_code", {"query": "A", "regex": "true"}),
        "regex_int": ("search_code", {"query": "A", "regex": 1}),
        "path_int": {"path": 5},
    }
    res = {}
    for name, spec in cases.items():
        tool, args = spec if isinstance(spec, tuple) else ("read_file", spec)
        v = reg.validate(tool, args)
        res[name] = "accepted" if hasattr(v, "args") else f"rejected:{v.code}"
    out(case="h004_coercion", results=res)


# ------------------------------------------------------------------ HARNESS-005


def h005_regex_backtracking():
    root = tmp_repo()
    (root / "lib" / "evil.txt").write_text("a" * 30 + "!\n")
    reg = registry(root, "python", timeout_seconds=1)
    t0 = time.monotonic()
    res = call(reg, "search_code", {"query": "(a+)+$", "regex": True, "path": "lib/evil.txt"})
    out(
        case="h005_regex_backtracking",
        configured_timeout=1,
        result=res,
        seconds=round(time.monotonic() - t0, 2),
    )


def h005_enumeration():
    root = tmp_repo()
    for d in range(40):
        sub = root / "lib" / f"d{d}"
        sub.mkdir()
        for i in range(500):
            (sub / f"f{i}.dart").write_text("x\n")
    reg = registry(root, "python", timeout_seconds=0.01)
    t0 = time.monotonic()
    res = call(reg, "search_code", {"query": "NOPE"})
    out(
        case="h005_enumeration",
        configured_timeout=0.01,
        files=20000,
        seconds=round(time.monotonic() - t0, 2),
        timed_out=res.get("timed_out"),
        truncated=res.get("truncated"),
    )


# ------------------------------------------------------------------ HARNESS-006


def _counts(result):
    tc = result.summary["tool_calls"]
    keys = ["proposed", "executed", "rejected", "aborted"]
    c = {k: tc.get(k) for k in keys}
    c["invariant_holds"] = tc["proposed"] == tc["executed"] + tc["rejected"] + tc.get("aborted", 0)
    return c


def _batch(n=3):
    return [{"id": f"t{i}", "name": "read_file", "input": {"path": "lib/a.dart"}} for i in range(n)]


def h006_interrupt_during_batch():
    from harness.providers.mock import MockProvider

    root = tmp_repo()
    tmp = Path(tempfile.mkdtemp())
    provider = MockProvider([{"tool_calls": _batch(3)}, {"stop_reason": "end_turn", "text": "x"}])
    agent, _ = _agent(root, provider, tmp, transmission_authorized=True)
    real = agent.registry.execute
    calls = {"n": 0}

    def flaky(validated, decision):
        calls["n"] += 1
        if calls["n"] == 2:
            raise KeyboardInterrupt
        return real(validated, decision)

    agent.registry.execute = flaky
    result = agent.run("task")
    out(
        case="h006_interrupt_during_batch",
        termination=str(result.termination_reason),
        **_counts(result),
    )


def h006_stop_reason(stop):
    from harness.providers.mock import MockProvider

    root = tmp_repo()
    tmp = Path(tempfile.mkdtemp())
    provider = MockProvider(
        [
            {"stop_reason": stop, "tool_calls": _batch(2), "text": "t"},
            {"stop_reason": "end_turn", "text": "x"},
        ]
    )
    agent, rec = _agent(root, provider, tmp, transmission_authorized=True)
    result = agent.run("task")
    started = sum(e["event_type"] == "tool_execution_started" for e in rec.events)
    out(
        case=f"h006_stop_{stop}_with_tool_calls",
        termination=str(result.termination_reason),
        tools_actually_started=started,
        model_requests=len(provider.requests),
        **_counts(result),
    )


def h006_internal_error_mid_batch():
    from harness.providers.mock import MockProvider

    root = tmp_repo()
    tmp = Path(tempfile.mkdtemp())
    provider = MockProvider([{"tool_calls": _batch(3)}, {"stop_reason": "end_turn", "text": "x"}])
    agent, _ = _agent(root, provider, tmp, transmission_authorized=True)
    real = agent.registry.authorize
    calls = {"n": 0}

    def broken(validated):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("simulated harness bug")
        return real(validated)

    agent.registry.authorize = broken  # registry.authorize itself catches Exception; patch above it
    result = agent.run("task")
    out(
        case="h006_internal_error_mid_batch",
        termination=str(result.termination_reason),
        **_counts(result),
    )


CASES = {
    "h001_read_fifo": h001_read_fifo,
    "h001_search_fifo_python": lambda: h001_search_fifo("python"),
    "h001_search_fifo_ripgrep": lambda: h001_search_fifo("ripgrep"),
    "h001_search_dir_with_fifo_python": lambda: h001_search_dir_with_fifo("python"),
    "h001_search_dir_with_fifo_ripgrep": lambda: h001_search_dir_with_fifo("ripgrep"),
    "h002_matrix_python": lambda: h002_matrix("python"),
    "h002_matrix_ripgrep": lambda: h002_matrix("ripgrep"),
    "h002_limit_python": lambda: h002_limit("python"),
    "h002_limit_ripgrep": lambda: h002_limit("ripgrep"),
    "h002_timeout_flags_python": lambda: h002_timeout_flags("python"),
    "h002_timeout_flags_ripgrep": lambda: h002_timeout_flags("ripgrep"),
    "h003_programmatic_authorization": h003_programmatic_authorization,
    "h003_output_sanitization": h003_output_sanitization,
    "h003_summary_vs_events": h003_summary_vs_events,
    "h004_coercion": h004_coercion,
    "h005_regex_backtracking": h005_regex_backtracking,
    "h005_enumeration": h005_enumeration,
    "h006_interrupt_during_batch": h006_interrupt_during_batch,
    "h006_stop_end_turn": lambda: h006_stop_reason("end_turn"),
    "h006_stop_pause_turn": lambda: h006_stop_reason("pause_turn"),
    "h006_stop_refusal": lambda: h006_stop_reason("refusal"),
    "h006_internal_error_mid_batch": h006_internal_error_mid_batch,
}

if __name__ == "__main__":
    CASES[sys.argv[1]]()
