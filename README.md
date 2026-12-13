# Tasco Engineering Harness — V0.1

An experimental, single-agent, **read-only code investigation harness**. It is a research environment for harness/context engineering, agent observability and evaluation. It is not a coding assistant.

An LLM investigates one repository through exactly three controlled tools (`list_files`, `read_file`, `search_code`). Every proposed tool call is validated, authorized by a deterministic fail-closed policy, executed (or rejected) and traced to JSONL.

- No agent frameworks. The loop is written by hand on the Anthropic Messages API's native tool use.
- No shell, write, network or git tools are exposed to the model.
- Synthetic fixtures are used for all tests and smoke runs. Real repository content is never sent anywhere without `--authorize-transmission`.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/SECURITY.md](docs/SECURITY.md), [docs/FUTURE_WORK.md](docs/FUTURE_WORK.md) and [HANDOFF_REPORT.md](HANDOFF_REPORT.md).

## Requirements

- Python 3.12 and [uv](https://docs.astral.sh/uv/)
- Optional: `rg` (ripgrep) on `PATH`. Without it, `search_code` uses the pure-Python backend, which applies the same policy.
- For live runs: an Anthropic credential (`ANTHROPIC_API_KEY`, or `ant auth login`) and `ANTHROPIC_MODEL`

## Quick start

```bash
uv sync                                   # install (creates .venv from uv.lock)
uv run pytest                             # tests (mocked provider, synthetic repos)
uv run ruff check . && uv run ruff format --check .

# Validate a config (no API calls). Model IDs come from the environment.
ANTHROPIC_MODEL=claude-opus-5-5 uv run harness validate --config configs/synthetic.yaml

# Mocked investigation (deterministic, scripted model turns)
uv run harness investigate --config configs/synthetic.yaml --provider mock \
  --mock-script fixtures/scenarios/scenario_a_solvable.yaml \
  --task "Analyze the notification initialization flow"

# Inspect a finished run (summary + event timeline; no source content)
uv run harness inspect-run --run-id <run_id>
```

## Live runs

```bash
export ANTHROPIC_MODEL=claude-opus-5-5     # any model ID; recorded in every trace
export ANTHROPIC_API_KEY=...               # or: ant auth login

# Synthetic repository (recommended first live run)
uv run harness investigate --config configs/synthetic.yaml \
  --task "Analyze the notification initialization flow" --authorize-transmission
```

### Authorizing transmission of repository content

Any non-mock provider receives file excerpts and search results from the configured repository. The harness refuses to start such a run unless `--authorize-transmission` is passed. This is an explicit, per-run operator decision, and it is recorded in the trace (`transmission_authorized`). Each config also declares `repository.classification: synthetic | proprietary`. Proprietary repositories print a warning even when authorized.

To investigate the real module, copy `configs/workspace.example.yaml` to `configs/workspace.yaml` (git-ignored), set `repository.path`, and only then decide whether to pass `--authorize-transmission`.

## Configuration

`configs/workspace.example.yaml` documents every field. Key points:

- `repository.path` is absolute, or relative to the config file. `access` must be `read_only`, and `classification` is required.
- `agent.model: ${ANTHROPIC_MODEL}` is expanded from the environment. Unset variables are a validation error.
- `agent.max_steps` counts model turns, `max_tool_calls` counts *proposed* calls, and `max_total_tokens` is the token budget (see [ARCHITECTURE.md § Token budget](docs/ARCHITECTURE.md#token-budget)).
- `tools.*` holds per-call limits. Model-requested limits above these are capped.
- `tracing.store_source_content: false` (default) keeps tool result bodies out of traces.

## Run output

```
runs/<run_id>/
  events.jsonl        # one event per line (see ARCHITECTURE.md § Trace events)
  summary.json        # counters, tokens, termination reason, hashes
  final_response.md   # the model's final report (may quote source lines)
```

Exit codes: `0` completed, `2` configuration/authorization error (no run started), `3` the run terminated for any reason other than `completed`.

## Layout

```
src/harness/
  cli.py                 Typer CLI: validate | investigate | inspect-run
  config.py              YAML -> env expansion -> Pydantic validation, config hash
  context/builder.py     versioned system prompt + task -> initial messages
  providers/             LLMProvider protocol, Anthropic adapter, scripted mock
  agent/                 manual loop (loop.py) and session state (session.py)
  tools/                 registry + list_files / read_file / search_code
  policy/                access policy (access.py) and exclusion list (exclusions.py)
  tracing/               JSONL recorder, redaction, repository revision
prompts/system_v0.1.md   versioned system prompt (front matter: prompt_id, version)
fixtures/                synthetic Flutter repo, out-of-scope sibling, mocked scenarios
examples/                sanitized traces from executed mocked runs
```
