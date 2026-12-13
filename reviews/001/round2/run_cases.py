"""Evidence runner for round 2. Improvements over ../run_all.py (kept unchanged for round 1):

- hypotheses and pass/fail predicates are declared here, before execution
- every case records return code, signal, duration, bounded stderr tail, and full stdout
- environment provenance (harness commit, dirty flag, python, rg, anthropic SDK, OS) is recorded
- results are appended as JSONL (one line per case per run), never overwritten

Usage (from the project dir):
    uv run --with jsonschema python reviews/001/round2/run_cases.py . <label> [timeout_s]
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent

# hypothesis = what the case can FALSIFY; predicate(result) -> True if the hypothesis is SUPPORTED
HYPOTHESES = {
    "n1_trace_counter": (
        "N1: rg counts a non-UTF-8 match as dropped_by_policy_recheck although no policy denial "
        "occurred",
        lambda r: (
            r["trace_meta"].get("dropped_by_policy_recheck", 0) >= 1
            and r["policy_denial_events"] == 0
        ),
    ),
    "n2_payload_exposure": (
        "N2: admission of a late-NUL file by the Python paths results in NUL reaching the model "
        "payload",
        lambda r: (
            r["read_file"]["payload_has_json_nul_escape"]
            or r["search_python"]["payload_has_json_nul_escape"]
        ),
    ),
    "rg_nul_beyond_buffer": (
        "rg suppresses matches from NUL-containing files regardless of NUL offset (dir walk)",
        lambda r: all(v == 0 for k, v in r.items() if k.endswith("dirwalk_ripgrep")),
    ),
    "adapter_end_turn_with_tool_use": (
        "HARNESS-006: the real Anthropic adapter path executes tools on stop_reason=end_turn",
        lambda r: r["tools_started"] > 0,
    ),
    "validation_semantics": (
        "HARNESS-004: Pydantic strict and JSON Schema conformance are NOT the same relation",
        lambda r: any(x["pydantic_strict"] != x["json_schema"] for x in r["rows"]),
    ),
    "trace_preserves_raw_arguments": (
        "HARNESS-004: existing traces preserve raw argument JSON types, so coercion is "
        "measurable offline",
        lambda r: (
            r["python_types"][0]["start_line"] == "str" and r["python_types"][1]["regex"] == "int"
        ),
    ),
    "adapter_unknown_stop_reason": (
        "an unknown stop_reason from the API terminates the run as unexpected_stop_reason "
        "(no crash, no tool execution)",
        lambda r: r["termination"] == "unexpected_stop_reason",
    ),
    "fixture_provenance": (
        "current traces identify the fixture content (commit + clean state) but NOT the build "
        "(harness_version is unchanged between 7abc379 and 9dcaaeb)",
        lambda r: (
            r["repository_revision"].get("available") is True and r["harness_version"] == "0.1.0"
        ),
    ),
}


def _cmd(argv: list[str], cwd: Path | None = None) -> str:
    try:
        return subprocess.run(
            argv, capture_output=True, text=True, cwd=cwd, timeout=10
        ).stdout.strip()
    except Exception as exc:  # provenance is best-effort, but failures are recorded
        return f"unavailable ({type(exc).__name__})"


def main() -> None:
    project = Path(sys.argv[1]).resolve()
    label = sys.argv[2]
    timeout = float(sys.argv[3]) if len(sys.argv) > 3 else 30
    python = Path(sys.executable)  # run via `uv run [--with jsonschema]` from the project
    rg = shutil.which("rg")
    provenance = {
        "label": label,
        "utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "harness_commit": _cmd(["git", "rev-parse", "HEAD"], project),
        "harness_src_dirty": bool(_cmd(["git", "status", "--porcelain", "--", "src"], project)),
        "python": _cmd([str(python), "-V"]),
        "anthropic_sdk": _cmd([str(python), "-c", "import anthropic;print(anthropic.__version__)"]),
        "rg": _cmd([rg, "--version"]).splitlines()[0] if rg else "not on PATH",
        "os": f"{platform.system()} {platform.release()} {platform.machine()}",
    }
    env = dict(os.environ, PYTHONPATH=str(project / "src"))
    out_path = HERE / "evidence" / f"results_{label}.jsonl"
    out_path.parent.mkdir(exist_ok=True)
    sys.path.insert(0, str(HERE))
    from cases import CASES

    with out_path.open("a", encoding="utf-8") as fh:
        for case in CASES:
            hypothesis, predicate = HYPOTHESES.get(case, ("(none declared)", None))
            t0 = time.monotonic()
            record = {"case": case, "hypothesis": hypothesis, "provenance": provenance}
            try:
                done = subprocess.run(
                    [str(python), str(HERE / "cases.py"), case],
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    env=env,
                    cwd=str(project),
                )
                record.update(
                    returncode=done.returncode,
                    stderr_tail=done.stderr[-2000:],
                    stdout=done.stdout[-20000:],
                )
                lines = done.stdout.strip().splitlines()
                try:
                    record["result"] = json.loads(lines[-1]) if len(lines) == 1 else None
                    if len(lines) != 1:
                        record["parse_error"] = f"expected exactly 1 stdout line, got {len(lines)}"
                except json.JSONDecodeError as exc:
                    record["result"], record["parse_error"] = None, str(exc)
            except subprocess.TimeoutExpired:
                record.update(returncode=None, timed_out_after_s=timeout, result=None)
            record["duration_s"] = round(time.monotonic() - t0, 3)
            if record.get("result") is not None and record.get("returncode") == 0 and predicate:
                try:
                    record["hypothesis_supported"] = bool(predicate(record["result"]))
                except Exception as exc:
                    record["hypothesis_supported"] = f"predicate error: {type(exc).__name__}"
            else:
                record["hypothesis_supported"] = "not evaluable (run failed)"
            fh.write(json.dumps(record, default=str) + "\n")
            short = record.get("result")
            status = f"rc={record.get('returncode')} supported={record['hypothesis_supported']}"
            print(
                f"{case}: {status}"
                f" {json.dumps(short)[:600] if short else record.get('stderr_tail', '')[-300:]}",
                flush=True,
            )


if __name__ == "__main__":
    main()
