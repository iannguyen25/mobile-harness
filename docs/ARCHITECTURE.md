# Architecture — Tasco Engineering Harness V0.1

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
    A->>T: run_started, context_constructed
    loop until termination
        A->>A: check max_steps, token projection
        A->>T: model_request_started
        A->>P: complete(system, messages, tools)
        P-->>A: response (or ProviderError → bounded retry)
        A->>T: model_response_received
        A->>A: append assistant content verbatim
        alt no tool calls
            A-->>U: final response (completed / empty / truncated / refusal)
        else tool calls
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

1. **No execution before authorization.** `Registry.execute` re-checks `decision.allowed`, and the loop calls it only after an allow decision.
2. **ID association.** Every `tool_use` in an assistant turn gets exactly one `tool_result` with the same `tool_use_id`, in the same order, in a single user message. If the run stops after a turn that proposed tools (budget, truncation), no further request is sent, so a dangling `tool_use` never reaches the API.
3. **Append-only history.** `response.assistant_content` (the SDK's own block objects, including thinking blocks and signatures) is appended unchanged. The system prompt and tool definitions are frozen for the whole run (tested).
4. **Bounded.** `max_steps` model turns, `max_tool_calls` proposed calls, `max_total_tokens`, and at most `max_retries` retries per turn with exponential backoff.
5. **Proposed vs executed.** Each proposed call ends up either *executed* (success or tool failure) or *rejected* (category `validation`, `policy` or `budget`). Invariant: `proposed = executed + rejected` (tested).

## Termination reasons

`completed` · `empty_response` · `max_steps_exceeded` · `max_tool_calls_exceeded` · `token_budget_exceeded` · `output_truncated` (stop_reason `max_tokens`; any tool call in that turn is never executed) · `model_refusal` · `unexpected_stop_reason` (e.g. `pause_turn`, which can't occur without server tools) · `provider_error` (fatal, or transient after retries) · `interrupted` · `internal_error`.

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
| `run_started` | harness_version, provider, model, config_sha256, repository_classification, repository_revision {commit, working_tree_dirty, changed_paths_count}, transmission_authorized, exclusion_policy_version, search_backend, limits |
| `context_constructed` | prompt_id, prompt_version, prompt_template_sha256, rendered_system_sha256, task, tools |
| `model_request_started` | iteration, attempt, model, message_count |
| `model_response_received` | iteration, attempt, model, request_id, stop_reason, tool_calls, input/output/cache tokens, usage_source, duration_ms |
| `model_request_retry` | iteration, next_attempt, delay_seconds |
| `tool_call_proposed` | iteration, tool_use_id, tool, arguments (sanitized) |
| `tool_authorization_evaluated` | stage (`validation` or `access_policy`), allowed, reason, detail |
| `tool_execution_started` / `_completed` | path; status, error_code, result_chars, duration_ms, meta (counts only) |
| `tool_execution_rejected` | category, code, message |
| `error_encountered` | stage, error_kind, status, message, will_retry |
| `budget_exceeded` | limit, value, maximum, measurement / estimate fields |
| `run_completed` | termination_reason, counters, duration |

Tool result bodies are written only when `tracing.store_source_content: true` (still redacted and truncated).

## Key design decisions (summary)

Full rationale and alternatives are in HANDOFF_REPORT.md § D.

- Conversation state uses the Anthropic wire shape. A future provider translates inside its own `complete()`.
- The harness owns retries (SDK `max_retries=0`), so each attempt is visible in the trace.
- `thinking` and `tool_choice` are not sent: adaptive thinking is the model default, and forced tool choice is rejected by current models. Server-side refusal fallback is not enabled, because it would silently switch models and hurt reproducibility.
- Tool arguments are validated with Pydantic rather than `strict: true` schemas, so malformed arguments are observable as structured rejections.
- Symlinks are never followed, even when the target is inside the root.
