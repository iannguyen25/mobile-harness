"""Command-line entry point: validate | investigate | inspect-run."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

from harness.agent import Agent, TerminationReason
from harness.config import Classification, ConfigError, WorkspaceConfig, load_config
from harness.context import DEFAULT_PROMPT_PATH, build_context
from harness.tools import ToolContext, ToolRegistry
from harness.tools.search_code import find_ripgrep
from harness.tracing import EventType, TraceRecorder, new_run_id
from harness.tracing.redact import redact_text

app = typer.Typer(add_completion=False, no_args_is_help=True, help=__doc__)
console = Console()

ConfigOpt = Annotated[Path, typer.Option("--config", "-c", help="Workspace YAML config.")]


def _load(config: Path, overrides: dict[str, Any] | None = None) -> WorkspaceConfig:
    try:
        return load_config(config, overrides)
    except ConfigError as exc:
        console.print(f"[bold red]Configuration error[/]\n{redact_text(str(exc))}")
        raise typer.Exit(2) from None


# ---------------------------------------------------------------------------- validate


@app.command()
def validate(config: ConfigOpt, prompt: Path = DEFAULT_PROMPT_PATH) -> None:
    """Validate configuration, repository root, prompt and tooling. Makes no API calls."""
    cfg = _load(config)
    table = Table(title=f"Configuration OK — {config}", show_header=False)
    table.add_row("project", f"{cfg.project.name} ({cfg.project.type})")
    table.add_row("repository root", str(cfg.repository.path))
    table.add_row("classification", cfg.repository.classification.value)
    table.add_row("provider / model", f"{cfg.agent.provider} / {cfg.agent.model}")
    table.add_row(
        "limits",
        f"steps={cfg.agent.max_steps} tool_calls={cfg.agent.max_tool_calls} "
        f"out/request={cfg.agent.max_output_tokens_per_request} total={cfg.agent.max_total_tokens}",
    )
    table.add_row("search backend", "ripgrep" if find_ripgrep() else "python (rg not on PATH)")
    table.add_row("tracing", f"{cfg.tracing.enabled} -> {cfg.tracing.output_directory}")
    table.add_row("config sha256", cfg.fingerprint()[:16] + "…")
    try:
        ctx = build_context(cfg, "validation probe", prompt)
        table.add_row("prompt", f"{ctx.prompt_id} v{ctx.prompt_version}")
    except (OSError, ValueError, KeyError) as exc:
        console.print(f"[bold red]Prompt error:[/] {exc}")
        raise typer.Exit(2) from None
    if cfg.agent.provider == "anthropic":
        has_key = bool(
            os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")
        )
        table.add_row("credentials", "present (value not shown)" if has_key else
                      "env key not set (an `ant auth login` profile also works)")  # fmt: skip
    console.print(table)


# ---------------------------------------------------------------------------- investigate


def _display(event: dict[str, Any]) -> None:
    et = event["event_type"]
    it = event.get("iteration")
    prefix = f"[dim]#{it}[/] " if it is not None else ""
    if et == EventType.RUN_STARTED:
        console.print(
            Panel.fit(
                f"run [bold]{event['run_id']}[/]\nprovider={event['provider']} "
                f"model={event['model']} search={event['search_backend']}\n"
                f"classification={event['repository_classification']} "
                f"transmission_authorized={event['transmission_authorized']}\n"
                f"tool_schemas_sha256={str(event.get('tool_schemas_sha256'))[:16]}… "
                f"search_backend_version={event.get('search_backend_version')}",
                title=f"Tasco Engineering Harness v{event['harness_version']}",
            )
        )
    elif et == EventType.MODEL_REQUEST_STARTED:
        console.print(f"{prefix}[cyan]→ model request[/] (attempt {event['attempt']})")
    elif et == EventType.MODEL_RESPONSE_RECEIVED:
        console.print(
            f"{prefix}[cyan]← response[/] stop={event['stop_reason']} "
            f"tool_calls={event['tool_calls']} tokens in/out="
            f"{event['input_tokens']}/{event['output_tokens']} ({event['usage_source']})"
        )
    elif et == EventType.TOOL_CALL_PROPOSED:
        args = json.dumps(event.get("arguments"), ensure_ascii=False)
        console.print(f"{prefix}  [yellow]proposed[/] {event['tool']} {args[:160]}")
    elif et == EventType.TOOL_AUTHORIZATION_EVALUATED:
        ok = event.get("allowed")
        mark = "[green]ALLOW[/]" if ok else "[bold red]DENY[/]"
        console.print(f"{prefix}    {mark} {event['stage']}: {event.get('reason')}")
    elif et == EventType.TOOL_EXECUTION_COMPLETED:
        colour = "green" if event["status"] == "success" else "red"
        code = f" ({event['error_code']})" if event.get("error_code") else ""
        console.print(
            f"{prefix}    [{colour}]{event['status']}[/]{code} {event['result_chars']} chars "
            f"{event['duration_ms']}ms"
        )
    elif et == EventType.TOOL_EXECUTION_REJECTED:
        console.print(f"{prefix}    [red]rejected[/] {event['category']}:{event['code']}")
    elif et == EventType.TOOL_EXECUTION_ABORTED:
        console.print(
            f"{prefix}    [bold red]aborted[/] {event['tool']} started={event['started']}"
        )
    elif et == EventType.ERROR_ENCOUNTERED:
        console.print(f"{prefix}[bold red]error[/] {event.get('stage')}: {event.get('message')}")
    elif et == EventType.MODEL_REQUEST_RETRY:
        console.print(f"{prefix}[magenta]retry[/] in {event['delay_seconds']}s")
    elif et == EventType.BUDGET_EXCEEDED:
        console.print(f"{prefix}[bold magenta]budget exceeded[/] {event['limit']}")


@app.command()
def investigate(
    config: ConfigOpt,
    task: Annotated[str, typer.Option("--task", "-t", help="Investigation task.")],
    provider: Annotated[
        str | None, typer.Option(help="Override agent.provider: anthropic | mock.")
    ] = None,
    mock_script: Annotated[
        Path | None, typer.Option(help="YAML script for the mock provider.")
    ] = None,
    authorize_transmission: Annotated[
        bool,
        typer.Option(
            "--authorize-transmission",
            help="Required for any non-mock provider: confirms you authorize sending repository "
            "content (file excerpts, search results) to the configured LLM provider.",
        ),
    ] = False,
    prompt: Path = DEFAULT_PROMPT_PATH,
    search_backend: Annotated[str, typer.Option(help="auto | ripgrep | python")] = "auto",
    show_final: Annotated[bool, typer.Option(help="Print the final report.")] = True,
) -> None:
    """Run one read-only investigation."""
    if not task.strip():
        console.print("[red]--task must not be empty[/]")
        raise typer.Exit(2)
    overrides: dict[str, Any] = {}
    if provider:
        overrides = {"agent": {"provider": provider}}
    cfg = _load(config, overrides)

    if cfg.agent.provider == "mock":
        if mock_script is None:
            console.print("[red]--mock-script is required with the mock provider[/]")
            raise typer.Exit(2)
        from harness.providers.mock import MockProvider

        llm = MockProvider.from_file(mock_script)
    else:
        if not authorize_transmission:
            console.print(
                Panel(
                    "This run would send repository content (file excerpts and search results) "
                    f"from [bold]{cfg.repository.path}[/] to the external provider "
                    f"'{cfg.agent.provider}'.\nRe-run with [bold]--authorize-transmission[/] "
                    "to confirm you are authorized to do so.",
                    title="Transmission not authorized",
                    border_style="red",
                )
            )
            raise typer.Exit(2)
        if cfg.repository.classification == Classification.PROPRIETARY:
            console.print(
                "[bold yellow]WARNING:[/] repository is classified as PROPRIETARY; content "
                "will be transmitted to the provider (operator-authorized)."
            )
        from harness.providers.anthropic_provider import AnthropicProvider

        llm = AnthropicProvider(
            cfg.agent.model, cfg.agent.request_timeout_seconds, cfg.agent.effort
        )

    from harness.policy import AccessPolicy

    policy = AccessPolicy(cfg.repository.path, cfg.tools.extra_excluded_patterns)
    try:
        registry = ToolRegistry.default(ToolContext(policy, cfg.tools), search_backend)
    except RuntimeError as exc:
        console.print(f"[red]{exc}[/]")
        raise typer.Exit(2) from None

    out_dir = cfg.tracing.output_directory if cfg.tracing.enabled else None
    recorder = TraceRecorder(new_run_id(), out_dir, listeners=[_display])
    agent = Agent(
        cfg, llm, registry, recorder, prompt_path=prompt,
        transmission_authorized=cfg.agent.provider == "mock" or authorize_transmission,
    )  # fmt: skip
    result = agent.run(task)
    _print_summary(result.summary)
    if show_final and result.final_text:
        console.print(Panel(Markdown(result.final_text), title="Final investigation report"))
    if result.termination_reason != TerminationReason.COMPLETED:
        raise typer.Exit(3)


def _print_summary(summary: dict[str, Any]) -> None:
    tc = summary["tool_calls"]
    tok = summary["tokens"]
    table = Table(title=f"Run summary — {summary['run_id']}", show_header=False)
    reason = summary["termination_reason"]
    colour = "green" if reason == "completed" else "red"
    # Loop termination is not task success; summaries from v0.1.0 lack task_outcome.
    table.add_row("loop termination", f"[{colour}]{reason}[/] {summary['termination_detail']}")
    table.add_row("task outcome", str(summary.get("task_outcome", "not recorded (pre-0.1.1)")))
    table.add_row("duration", f"{summary['duration_seconds']}s")
    table.add_row(
        "model", f"{summary['provider']} / {', '.join(summary['models_reported']) or '-'}"
    )
    table.add_row(
        "turns / requests / retries",
        f"{summary['model_turns']} / {summary['model_requests']} / "
        f"{summary['model_request_retries']}",
    )
    table.add_row(
        "tool calls",
        f"proposed={tc['proposed']} executed={tc['executed']} rejected={tc['rejected']} "
        f"aborted={tc.get('aborted', 'n/a')} failed={tc['failed']}",
    )
    if tc["rejected_by_reason"]:
        table.add_row("rejections", json.dumps(tc["rejected_by_reason"]))
    table.add_row(
        "tokens",
        f"in={tok['input']} out={tok['output']} total={tok['total_counted_against_budget']}"
        f"/{tok['budget']} [{tok['source']}]",
    )
    table.add_row("final response", str(summary["final_response_path"]))
    table.add_row("events", str(summary["events_path"]))
    console.print(table)


# ---------------------------------------------------------------------------- inspect-run


@app.command("inspect-run")
def inspect_run(
    run_id: Annotated[str, typer.Option("--run-id", help="Run ID to inspect.")],
    runs_dir: Annotated[Path, typer.Option(help="Directory containing run folders.")] = Path(
        "runs"
    ),
    events: Annotated[bool, typer.Option(help="Show the event timeline.")] = True,
) -> None:
    """Show a completed run's summary and event timeline (no source content)."""
    if "/" in run_id or ".." in run_id or not run_id.strip():
        console.print("[red]invalid run id[/]")
        raise typer.Exit(2)
    run_dir = runs_dir / run_id
    summary_path = run_dir / "summary.json"
    if not summary_path.is_file():
        console.print(f"[red]run not found:[/] {run_dir}")
        raise typer.Exit(2)
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    _print_summary(summary)
    if events:
        table = Table(title="Events")
        for col in ("seq", "iter", "event", "tool", "detail"):
            table.add_column(col)
        with (run_dir / "events.jsonl").open(encoding="utf-8") as fh:
            for line in fh:
                ev = json.loads(line)
                table.add_row(
                    str(ev["seq"]),
                    str(ev.get("iteration", "")),
                    ev["event_type"],
                    ev.get("tool", ""),
                    _event_detail(ev),
                )
        console.print(table)


def _event_detail(ev: dict[str, Any]) -> str:
    et = ev["event_type"]
    if et == EventType.TOOL_CALL_PROPOSED:
        return json.dumps(ev.get("arguments"), ensure_ascii=False)[:100]
    if et == EventType.TOOL_AUTHORIZATION_EVALUATED:
        return f"{ev.get('stage')}: {'allow' if ev.get('allowed') else 'DENY'} {ev.get('reason')}"
    if et == EventType.TOOL_EXECUTION_COMPLETED:
        return f"{ev['status']} {ev.get('error_code') or ''} {ev['result_chars']}c"
    if et == EventType.TOOL_EXECUTION_REJECTED:
        return f"{ev['category']}:{ev['code']}"
    if et == EventType.TOOL_EXECUTION_ABORTED:
        return f"started={ev['started']} reason={ev['reason']}"
    if et == EventType.MODEL_REQUEST_PREPARED:
        markers = ev.get("markers_in_tool_results")
        return f"tool_results={ev['tool_result_ids']}" + (f" markers={markers}" if markers else "")
    if et == EventType.MODEL_RESPONSE_RECEIVED:
        return (
            f"stop={ev['stop_reason']} calls={ev['tool_calls']} "
            f"in/out={ev['input_tokens']}/{ev['output_tokens']}"
        )
    if et == EventType.ERROR_ENCOUNTERED:
        return f"{ev.get('stage')}: {ev.get('message')}"
    if et == EventType.BUDGET_EXCEEDED:
        return f"{ev['limit']} {ev['value']}/{ev['maximum']}"
    if et == EventType.RUN_COMPLETED:
        return ev["termination_reason"]
    return ""


if __name__ == "__main__":
    app()
