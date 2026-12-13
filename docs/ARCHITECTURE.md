# Architecture — Tasco Engineering Harness V0.1.1

> V0.1.1 changes (Review #001) are marked **[0.1.1]**. Corrections to V0.1 statements are listed in [ERRATA_v0.1.md](ERRATA_v0.1.md).

## Components

```mermaid
flowchart LR
    CLI[cli.py] --> CFG[config.py]
    CLI --> AG[agent/loop.py]
    AG --> CTX[context/builder.py]
    CTX --> PR[(prompts/system_v0.1.md)]
    AG --> PROV{{LLMProvider}}
    PROV --> ANT[anthropic_provider.py]
    PROV --> MOCK[mock.py]
    AG --> REG[tools/registry.py]
    REG --> LF[list_files]
    REG --> RF[read_file]
    REG --> SC[search_code]
    LF & RF & SC --> POL[policy/access.py]
    POL --> EXC[policy/exclusions.py]
    AG --> TR[tracing/recorder.py]
    TR --> RED[tracing/redact.py]
    AG --> SS[agent/session.py]
```

| Component | Responsibility |
|---|---|
| `config.py` | Load YAML, expand `${ENV}`, resolve a relative repo path, validate strictly (`extra="forbid"`), compute `fingerprint()` (SHA-256 of canonical JSON). |
| `context/builder.py` | Render the versioned prompt template with project facts and limits, and wrap the task. Returns the prompt version and hashes. No retrieval of any kind. |
| `providers/base.py` | `LLMProvider` protocol (`complete(ModelRequest) -> ModelResponse`), normalized `StopReason`, `TokenUsage`, `ProviderError(kind)`. |
| `providers/anthropic_provider.py` | One Messages API call. SDK retries are off and errors are mapped to transient, timeout or fatal. Assistant content is returned verbatim for echo. |
| `providers/mock.py` | Scripted responses and injected errors from YAML. Records every request for assertions. |
| `agent/loop.py` | The manual loop: budgets, retries, the validate/authorize/execute pipeline, tool_result assembly, termination, summary. |
| `agent/session.py` | Counters, token totals, termination reason. Plain data. |
| `tools/registry.py` | The only tool surface. Splits dispatch into `validate`, `authorize` and `execute`. |
| `tools/*.py` | Tool implementations. Each declares a Pydantic args model (JSON schema with `additionalProperties: false`). |
| `policy/access.py` | Deterministic path authorization (rules below). Never raises; fails closed. |
| `policy/exclusions.py` | Versioned exclusion list shared by every tool and both search backends. |
| `tracing/*` | JSONL events, `summary.json`, redaction and size bounds, best-effort git revision. |

## Execution sequence

```mermaid
sequenceDiagram
    participant U as Operator (CLI)
    participant A as Agent loop
    participant P as Provider
    participant R as Registry
    participant X as AccessPolicy
    participant T as Trace
    U->>A: task
    A->>T: run_started (build provenance, tool_schemas_sha256)
    A->>A: transmission check (external provider requires authorization)
    A->>T: context_constructed
    loop until termination
        A->>A: check max_steps, token projection
        A->>P: prepare(system, messages, tools)
        P-->>A: PreparedRequest (exact outgoing params)
        A->>T: model_request_prepared (tool_result_ids, marker ids)
        loop attempts (bounded retries)
            A->>T: model_request_started (attempt, prepared_seq)
            A->>P: complete(prepared)
            P-->>A: response or ProviderError
        end
        A->>T: model_response_received (accepted attempt, prepared_seq)
        A->>A: append assistant content verbatim
        alt stop_reason != tool_use or no tool calls
            A->>T: tool_call_proposed + tool_execution_rejected (response_state) for any calls
            A-->>U: final response / stop (completed / empty / truncated / refusal / unexpected)
        else stop_reason == tool_use
            A->>T: tool_call_proposed ×N
            A->>A: check max_tool_calls, reported tokens
            loop each call, in order
                A->>R: validate(name, args)
                R->>X: authorize(path)
                A->>T: tool_authorization_evaluated
                alt allowed
                    A->>T: tool_execution_started
                    R-->>A: ToolResult
                    A->>T: tool_execution_completed
                else denied / invalid
                    A->>T: tool_execution_rejected
                end
            end
            A->>A: one user message with all tool_results (same order, same ids)
        end
    end
    A->>T: run_completed, summary.json, final_response.md
```

## Loop invariants

0. **[0.1.1] No transmission without authorization, enforced in the core.** `Agent.run` refuses any provider that does not declare `transmits_externally = False` unless `transmission_authorized=True`. The check runs before context construction and before any request is prepared. It ends the run with `transmission_not_authorized`. A provider class that omits the attribute is treated as external (fail-closed). The CLI check (`--authorize-transmission`) remains as the operator-facing layer.
1. **No execution before authorization.** `Registry.execute` re-checks `decision.allowed`, and the loop calls it only after an allow decision. **[0.1.1]** Tools also run only when the response's `stop_reason` is `tool_use`. A `tool_use` block in a response with any other stop reason (`end_turn`, `pause_turn`, `refusal`, an unknown value) is recorded as proposed and rejected with category `response_state` (code = raw stop reason). `max_tokens` keeps `budget:output_truncated`. No follow-up request is made.
2. **ID association.** Every `tool_use` in an assistant turn gets exactly one `tool_result` with the same `tool_use_id`, in the same order, in a single user message. If the run stops after a turn that proposed tools (budget, truncation), no further request is sent, so a dangling `tool_use` never reaches the API.
3. **Append-only history.** `response.assistant_content` (the SDK's own block objects, including thinking blocks and signatures) is appended unchanged. The system prompt and tool definitions are frozen for the whole run (tested).
4. **Bounded.** `max_steps` model turns, `max_tool_calls` proposed calls, `max_total_tokens`, and at most `max_retries` retries per turn with exponential backoff.
5. **Proposed vs executed. [0.1.1]** Each proposed call ends up *executed* (success or tool failure), *rejected* (category `validation`, `policy`, `budget` or `response_state`), or *aborted*. Aborted means the run stopped mid-batch through an interrupt or internal error, and the call is split by whether execution had **started** (`tool_execution_started` emitted) or **not started**. Invariant for **finalised runs** (`run_completed` written): `proposed = executed + rejected + aborted`. It is reported as `accounting_invariant_holds` and tested for interrupt and internal-error paths. An abrupt process termination (SIGKILL, crash, power loss) writes no `run_completed`, so its trace is **incomplete evidence** and the invariant does not apply. V0.1 claimed `proposed = executed + rejected` as "tested", but that was tested only on non-exceptional paths (see errata).

## Termination reasons

**[0.1.1]** `transmission_not_authorized` · `completed` · `empty_response` · `max_steps_exceeded` · `max_tool_calls_exceeded` · `token_budget_exceeded` · `output_truncated` (stop_reason `max_tokens`; any tool call in that turn is never executed) · `model_refusal` · `unexpected_stop_reason` (`pause_turn`, unknown stop reasons, or any non-`tool_use` response carrying tool calls) · `provider_error` (fatal, or transient after retries) · `interrupted` · `internal_error`.

**[0.1.1] Loop termination is not task outcome.** `termination_reason` says how the loop ended. `completed` means the model ended its turn with non-empty text, *not* that the investigation is correct or complete. Every summary carries `task_outcome: "not_evaluated"` and a `termination_semantics` note. The CLI labels the row "loop termination". Task evaluation is the job of an external, protocol-defined scorer (docs/PILOT_PROTOCOL_DRAFT.md).

## Token budget

**What is counted.** For every model response, the API-reported `input_tokens + cache_creation_input_tokens + cache_read_input_tokens + output_tokens` is added to `tokens_used`. Every request resends the whole conversation, so this is the cumulative billed-token volume of the run, not the size of the final context. Output tokens include thinking tokens as reported by the API.

**How it is enforced.**

1. *Before each request (projection, an estimate):* `tokens_used + estimated_next_input + max_output_tokens_per_request > max_total_tokens` stops the run before calling. `estimated_next_input = (previous request's reported input + output) + chars(new tool results) / 4`. The output reservation is the worst case.
2. *After each response (reported, exact):* if `tokens_used >= max_total_tokens` and the model proposed tool calls, the calls are rejected (`budget:max_total_tokens`) and the run stops. A final answer that arrives over budget is still accepted (the tokens are already spent).

**Limitations.** The 4-chars/token heuristic is crude. Code and non-English text tokenize differently, so the projection can be off by tens of percent in either direction. `messages.count_tokens` would be exact but costs an extra API call per turn, so it isn't used in V0.1. The first request is estimated from the system prompt, messages and tool JSON. When a provider omits usage, the response is counted as `responses_without_usage` and the summary's `tokens.source` says so. Nothing is fabricated. `max_output_tokens_per_request` is a per-request API ceiling: hitting it ends the run with `output_truncated`. Cost is not computed.

## Trace events

Common fields: `run_id, event_id (uuid4), seq, timestamp (UTC ms), event_type`. All values pass through `sanitize()` (secret redaction, 500-character string cap, 50-item container cap).

| event_type | Key fields |
|---|---|
| `run_started` | harness_version, **build** (see Provenance), provider, **provider_transmits_externally**, model, config_sha256, repository_classification, repository_revision {commit, working_tree_dirty, changed_paths_count}, transmission_authorized, exclusion_policy_version, search_backend, **search_backend_version**, **tool_schemas_sha256**, **marker_ids**, limits |
| `context_constructed` | prompt_id, prompt_version, prompt_template_sha256, rendered_system_sha256, task, tools |
| **`model_request_prepared`** [0.1.1] | iteration, message_count, tool_result_ids, tool_result_count, tool_result_count_total; when markers are configured: markers_in_tool_results, markers_in_other_content, marker_unreadable_tool_results |
| `model_request_started` | iteration, attempt, **prepared_seq**, model, message_count, max_output_tokens |
| `model_response_received` | iteration, attempt, **prepared_seq**, model, request_id, stop_reason, tool_calls, input/output/cache tokens, usage_source, duration_ms |
| `model_request_retry` | iteration, next_attempt, delay_seconds |
| `tool_call_proposed` | iteration, tool_use_id, tool, arguments (sanitized) |
| `tool_authorization_evaluated` | stage (`validation` or `access_policy`), allowed, reason, detail |
| `tool_execution_started` / `_completed` | path; status, error_code, result_chars, duration_ms, meta (counts only) |
| `tool_execution_rejected` | category (`validation` / `policy` / `budget` / `response_state`), code, message |
| **`tool_execution_aborted`** [0.1.1] | tool_use_id, tool, started (bool), reason (termination reason) |
| `error_encountered` | stage, error_kind, status, message, will_retry |
| `budget_exceeded` | limit, value, maximum, measurement / estimate fields |
| `run_completed` | termination_reason, task_outcome, counters (incl. tool_calls_aborted, accounting_invariant_holds), duration |

Tool result bodies are written only when `tracing.store_source_content: true` (still redacted and truncated). Because of the 500-character cap, a stored `result_payload` **cannot** show what the model received beyond its first ~500 characters. Delivery evidence (below) is computed before sanitization for that reason.

## [0.1.1] Delivery evidence: prepared requests, attempts, accepted responses

Three distinct things are recorded:

| Concept | Event | Meaning |
|---|---|---|
| Prepared request | `model_request_prepared` (its `seq` is the request's identity) | The exact provider parameters built once per turn by `provider.prepare()`. For the Anthropic adapter, these are the keyword arguments passed unchanged to `messages.create` on every attempt. |
| Request attempt | `model_request_started` (`attempt`, `prepared_seq`) | One call to `provider.complete(prepared)`. Retries share `prepared_seq`. An attempt may fail before or after reaching the network. |
| Accepted response | `model_response_received` (`attempt`, `prepared_seq`) | The attempt whose response the loop used. |

`tool_result_ids` are read from the **prepared provider parameters** (the `tool_result` blocks after the last assistant message of `params["messages"]`), not from the loop's planned session state. They are listed in payload order. A test with a provider that reorders its payload shows the evidence follows the payload. **Limit:** this is the harness's last representation before the SDK. SDK serialization, HTTP transport and any proxy are not observed. A prepared request whose attempts all fail was never *accepted*. Whether it was received by the API is not knowable from the client.

**Markers.** `tracing.markers` maps short ids (`^[a-z][a-z0-9_]{0,39}$`) to literal strings (≤ 200 chars, ≤ 20 markers, no control characters, `"` or `\`). For each prepared request, the harness tests each marker as a **case-sensitive substring** of the exact tool-result strings, before sanitization or truncation:

- `markers_in_tool_results`: `{tool_use_id: [marker ids]}` for the tool results new in this request.
- `markers_in_other_content`: marker ids found in the system prompt and every non-tool-result block of the request (task text, assistant text, tool_use inputs). Tool results, earlier or new, are never counted here. This side is matched against a JSON serialization of those parts, which is why marker values may not contain `"`, `\` or control characters (they would be escaped and never match). Tool definitions (`tools`) are not scanned.
- Only ids are stored, never marker values or source content. Tests check that a marker value placed beyond the 500-character trace boundary is reported *and* absent from `events.jsonl`, `summary.json` and `tool_schemas.json`.
- Non-text tool-result content is reported as `marker_unreadable_tool_results` (not as absent).

**Interpretation limits.** A marker id in `markers_in_tool_results` means the string was present in content *prepared for transmission*, and if that request's response was accepted, the content was part of an accepted request. It is **not** evidence that the model read, attended to, understood or acted on it. Substring matching does not see re-encoded, split or paraphrased variants. Markers are evaluated per prepared request, not per executed tool. A tool result that is never followed by another prepared request (the run stopped) is never transmitted and is therefore never reported.

## [0.1.1] Provenance

`run_started.build` and `summary.build`, from `harness/provenance.py`:

- `harness_version` (`harness.HARNESS_VERSION`, = pyproject version).
- `git`: `commit` (full SHA), `build_paths` (`src`, `prompts`, `pyproject.toml`, `uv.lock`), `build_dirty` (any uncommitted or untracked change under those paths), `build_changed_paths_count`. If git or the project checkout is unavailable (e.g. installed wheel), `available: false` with a reason. A run is attributable to a commit only when `available` is true and `build_dirty` is false.
- `runtime`: python version, implementation, platform.
- `dependencies`: installed versions of anthropic, httpx2, pydantic, pydantic-core, pyyaml, typer, rich (`importlib.metadata`; `null` if not installed).
- `search_backend_version`: first line of `rg --version`, or `null` for the Python backend.
- `tool_schemas.json`: the exact tool list given to the provider, written to the run directory. `tool_schemas_sha256` is the SHA-256 of its canonical JSON (keys sorted, separators `,` `:`, UTF-8, `ensure_ascii=False`). Tests check the stored file equals what the provider received, and that the hash changes when one description changes by a single space.

## [0.1.1] Offline validation reference (measurement, not runtime)

Runtime argument validation is **unchanged** (Pydantic models; lax mode coerces some types, e.g. `"false"` for a boolean). For research measurements, the declared offline reference is **jsonschema 4.26.0, Draft 2020-12** (`Draft202012Validator`) applied to the advertised schema in `tool_schemas.json`. It is not a project dependency. Run it with `uv run --with jsonschema==4.26.0`. Each observed tool call is classified as:

- **conformant**: the arguments recorded in the trace validate against the advertised schema;
- **non-conformant**: they fail validation;
- **not evaluable**: the recorded arguments were transformed by trace sanitization, so the original cannot be reconstructed. That covers the `[REDACTED…]` marker, the `…[N chars truncated]` suffix and the `…[N more items]` container cap. It also covers a missing or unreadable `tool_schemas.json`.

**Regex dialect limitation.** JSON Schema `pattern` is defined against ECMA-262 regular expressions. jsonschema 4.26.0 evaluates `pattern` with Python `re` unless a different format/regex engine is configured. The two dialects differ (e.g. `\d` Unicode semantics, lookbehind, `$` before a trailing newline). Conformance verdicts for `pattern`-constrained fields are therefore relative to Python `re`, and must be reported as such. The current advertised schemas use `pattern` only for `search_code.file_extension`.

## Key design decisions (summary)

Full rationale and alternatives are in HANDOFF_REPORT.md § D.

- Conversation state uses the Anthropic wire shape. A future provider translates inside its own `complete()`.
- The harness owns retries (SDK `max_retries=0`), so each attempt is visible in the trace.
- `thinking` and `tool_choice` are not sent: adaptive thinking is the model default, and forced tool choice is rejected by current models. Server-side refusal fallback is not enabled, because it would silently switch models and hurt reproducibility.
- Tool arguments are validated with Pydantic rather than `strict: true` schemas, so malformed arguments are observable as structured rejections.
- Symlinks are never followed, even when the target is inside the root.
