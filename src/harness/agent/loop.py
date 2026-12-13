"""Manual agent loop.

    task -> context -> [budget check -> model request (bounded retries) -> response
            -> for each proposed tool call, in order:
                 proposed -> validate -> authorize -> execute | reject
            -> tool results (one user message, same order, matched by tool_use_id)] * N
         -> final response -> summary

Invariants:
  - A tool is executed only after validate() succeeded AND authorize() allowed it.
  - Every tool_use id in an assistant turn gets exactly one tool_result in the next user
    turn, in the same order. If the run must stop before results are sent, no further
    model request is made (so a dangling tool_use is never sent to the API).
  - The loop is bounded by max_steps (model turns), max_tool_calls (proposed calls) and
    max_total_tokens. Retries are bounded by agent.max_retries per turn.
  - Assistant content is appended back verbatim (append-only history).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from harness import HARNESS_VERSION
from harness.agent.session import RejectionCategory, SessionState, TerminationReason
from harness.config import WorkspaceConfig
from harness.context import DEFAULT_PROMPT_PATH, BuiltContext, build_context
from harness.policy.exclusions import EXCLUSION_POLICY_VERSION
from harness.providers import (
    LLMProvider,
    ModelRequest,
    ModelResponse,
    ProviderError,
    StopReason,
    ToolCall,
)
from harness.tools import ToolRegistry, ToolResult, ValidationFailure
from harness.tracing import EventType, TraceRecorder
from harness.tracing.repo_info import repository_revision

CHARS_PER_TOKEN_ESTIMATE = 4  # crude, labelled as an estimate wherever it is used


@dataclass(frozen=True)
class RunResult:
    run_id: str
    termination_reason: TerminationReason
    final_text: str | None
    summary: dict[str, Any]
    run_dir: Path | None


class _Stop(Exception):
    def __init__(self, reason: TerminationReason, detail: str = "") -> None:
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


class Agent:
    def __init__(
        self,
        config: WorkspaceConfig,
        provider: LLMProvider,
        registry: ToolRegistry,
        recorder: TraceRecorder,
        *,
        prompt_path: Path = DEFAULT_PROMPT_PATH,
        transmission_authorized: bool = False,
        sleep: Callable[[float], None] = time.sleep,
        record_repo_revision: bool = True,
    ) -> None:
        self.config = config
        self.provider = provider
        self.registry = registry
        self.recorder = recorder
        self.prompt_path = prompt_path
        self.transmission_authorized = transmission_authorized
        self._sleep = sleep
        self._record_repo_revision = record_repo_revision

    # ------------------------------------------------------------------ public

    def run(self, task: str) -> RunResult:
        state = SessionState(run_id=self.recorder.run_id)
        started_wall = datetime.now(UTC)
        started = time.monotonic()
        context: BuiltContext | None = None
        revision: dict[str, Any] = {"available": False, "reason": "not recorded"}
        if self._record_repo_revision:
            revision = repository_revision(self.config.repository.path)

        self.recorder.emit(
            EventType.RUN_STARTED,
            harness_version=HARNESS_VERSION,
            provider=self.provider.name,
            model=self.provider.model,
            config_sha256=self.config.fingerprint(),
            project=self.config.project.name,
            repository_classification=self.config.repository.classification.value,
            repository_revision=revision,
            transmission_authorized=self.transmission_authorized,
            exclusion_policy_version=EXCLUSION_POLICY_VERSION,
            search_backend=self.registry.search_backend(),
            limits={
                "max_steps": self.config.agent.max_steps,
                "max_tool_calls": self.config.agent.max_tool_calls,
                "max_output_tokens_per_request": self.config.agent.max_output_tokens_per_request,
                "max_total_tokens": self.config.agent.max_total_tokens,
                "max_retries": self.config.agent.max_retries,
                "effort": self.config.agent.effort,
            },
        )
        try:
            context = build_context(self.config, task, self.prompt_path)
            state.messages = list(context.messages)
            self.recorder.emit(
                EventType.CONTEXT_CONSTRUCTED,
                prompt_id=context.prompt_id,
                prompt_version=context.prompt_version,
                prompt_template_sha256=context.prompt_template_sha256,
                rendered_system_sha256=context.rendered_system_sha256,
                system_chars=len(context.system),
                task=task,
                tools=self.registry.names,
            )
            self._loop(state, context)
        except _Stop as stop:
            state.termination_reason = stop.reason
            state.termination_detail = stop.detail
        except KeyboardInterrupt:
            state.termination_reason = TerminationReason.INTERRUPTED
            state.termination_detail = "interrupted by operator"
        except Exception as exc:  # recorded, never swallowed silently
            state.termination_reason = TerminationReason.INTERNAL_ERROR
            state.termination_detail = type(exc).__name__
            self.recorder.emit(
                EventType.ERROR_ENCOUNTERED, stage="internal", error_type=type(exc).__name__,
                message=str(exc),
            )  # fmt: skip

        assert state.termination_reason is not None  # noqa: S101 - type narrowing
        duration = time.monotonic() - started
        final_path = None
        if state.final_text is not None:
            final_path = self.recorder.write_text("final_response.md", state.final_text)

        summary = self._summary(state, context, revision, started_wall, duration, final_path)
        self.recorder.emit(
            EventType.RUN_COMPLETED,
            termination_reason=state.termination_reason.value,
            termination_detail=state.termination_detail,
            duration_seconds=round(duration, 3),
            steps=state.steps,
            tool_calls_proposed=state.tool_calls_proposed,
            tool_calls_executed=state.tool_calls_executed,
            tool_calls_rejected=state.tool_calls_rejected,
            input_tokens=state.input_tokens,
            output_tokens=state.output_tokens,
        )
        self.recorder.write_json("summary.json", summary)
        self.recorder.close()
        return RunResult(
            run_id=state.run_id,
            termination_reason=state.termination_reason,
            final_text=state.final_text,
            summary=summary,
            run_dir=self.recorder.run_dir,
        )

    # ------------------------------------------------------------------ loop

    def _loop(self, state: SessionState, context: BuiltContext) -> None:
        cfg = self.config.agent
        tools = self.registry.api_schemas()  # frozen for the whole run
        pending_chars = (
            len(context.system) + len(json.dumps(state.messages)) + len(json.dumps(tools))
        )
        last_request_tokens = 0  # input+output tokens of the previous request (API reported)

        while True:
            if state.steps >= cfg.max_steps:
                self._budget(state, "max_steps", state.steps, cfg.max_steps)
                raise _Stop(TerminationReason.MAX_STEPS_EXCEEDED, f"limit {cfg.max_steps}")

            # Pre-request token check (estimate; see docs/ARCHITECTURE.md#token-budget).
            estimated_input = last_request_tokens + pending_chars // CHARS_PER_TOKEN_ESTIMATE
            projected = state.tokens_used + estimated_input + cfg.max_output_tokens_per_request
            if projected > cfg.max_total_tokens:
                self._budget(
                    state, "max_total_tokens", state.tokens_used, cfg.max_total_tokens,
                    estimated_next_input_tokens=estimated_input,
                    reserved_output_tokens=cfg.max_output_tokens_per_request,
                    measurement="api_reported_so_far + estimated_next_request",
                )  # fmt: skip
                raise _Stop(
                    TerminationReason.TOKEN_BUDGET_EXCEEDED,
                    f"projected {projected} > budget {cfg.max_total_tokens} (estimate)",
                )

            state.steps += 1
            request = ModelRequest(
                system=context.system,
                messages=state.messages,
                tools=tools,
                max_output_tokens=cfg.max_output_tokens_per_request,
            )
            response = self._request_with_retries(state, request)
            state.add_usage(response.usage)
            state.models_reported.add(response.model)
            if response.usage.total_input is not None and response.usage.output_tokens is not None:
                last_request_tokens = response.usage.total_input + response.usage.output_tokens
            else:
                last_request_tokens += pending_chars // CHARS_PER_TOKEN_ESTIMATE
            state.messages.append({"role": "assistant", "content": response.assistant_content})

            if response.stop_reason == StopReason.REFUSAL:
                raise _Stop(TerminationReason.MODEL_REFUSAL, response.raw_stop_reason or "")

            if response.stop_reason == StopReason.MAX_TOKENS:
                # Output was cut off; a trailing tool_use may be incomplete -> never execute it.
                for call in response.tool_calls:
                    self._propose(state, call)
                    self._reject(state, call, RejectionCategory.BUDGET, "output_truncated",
                                 "model output hit max_tokens; call not executed")  # fmt: skip
                state.final_text = response.text or None
                raise _Stop(
                    TerminationReason.OUTPUT_TRUNCATED,
                    f"max_output_tokens_per_request={cfg.max_output_tokens_per_request}",
                )

            if not response.tool_calls:
                if response.stop_reason != StopReason.END_TURN:
                    state.final_text = response.text or None
                    raise _Stop(
                        TerminationReason.UNEXPECTED_STOP_REASON, response.raw_stop_reason or ""
                    )
                if not response.text.strip():
                    raise _Stop(TerminationReason.EMPTY_RESPONSE, "end_turn without text")
                state.final_text = response.text
                raise _Stop(TerminationReason.COMPLETED)

            # ---- tool calls ------------------------------------------------------
            for call in response.tool_calls:
                self._propose(state, call)

            over_calls = state.tool_calls_proposed > cfg.max_tool_calls
            over_tokens = state.tokens_used >= cfg.max_total_tokens
            if over_calls or over_tokens:
                code = "max_tool_calls" if over_calls else "max_total_tokens"
                for call in response.tool_calls:
                    self._reject(state, call, RejectionCategory.BUDGET, code,
                                 "budget exhausted before execution")  # fmt: skip
                if over_calls:
                    self._budget(
                        state, "max_tool_calls", state.tool_calls_proposed, cfg.max_tool_calls
                    )
                    raise _Stop(
                        TerminationReason.MAX_TOOL_CALLS_EXCEEDED, f"limit {cfg.max_tool_calls}"
                    )
                self._budget(state, "max_total_tokens", state.tokens_used, cfg.max_total_tokens,
                             measurement="api_reported")  # fmt: skip
                raise _Stop(TerminationReason.TOKEN_BUDGET_EXCEEDED, "api-reported usage")

            results = [self._handle_call(state, call) for call in response.tool_calls]
            tool_result_blocks = [
                {
                    "type": "tool_result",
                    "tool_use_id": call.id,
                    "content": result.to_model_payload(),
                    "is_error": not result.ok,
                }
                for call, result in zip(response.tool_calls, results, strict=True)
            ]
            state.messages.append({"role": "user", "content": tool_result_blocks})
            pending_chars = sum(len(b["content"]) for b in tool_result_blocks)

    # ------------------------------------------------------------------ provider

    def _request_with_retries(self, state: SessionState, request: ModelRequest) -> ModelResponse:
        cfg = self.config.agent
        attempts = cfg.max_retries + 1
        for attempt in range(1, attempts + 1):
            state.model_requests += 1
            self.recorder.emit(
                EventType.MODEL_REQUEST_STARTED,
                iteration=state.steps,
                attempt=attempt,
                model=self.provider.model,
                message_count=len(request.messages),
                max_output_tokens=request.max_output_tokens,
            )
            t0 = time.monotonic()
            try:
                response = self.provider.complete(request)
            except ProviderError as err:
                retry = err.retryable and attempt < attempts
                self.recorder.emit(
                    EventType.ERROR_ENCOUNTERED,
                    stage="model_request",
                    iteration=state.steps,
                    attempt=attempt,
                    error_kind=err.kind.value,
                    status=err.status,
                    message=str(err),
                    will_retry=retry,
                    duration_ms=_ms(t0),
                )
                if not retry:
                    raise _Stop(
                        TerminationReason.PROVIDER_ERROR, f"{err.kind.value}: {err}"
                    ) from None
                delay = cfg.retry_base_delay_seconds * (2 ** (attempt - 1))
                state.retries += 1
                self.recorder.emit(
                    EventType.MODEL_REQUEST_RETRY, iteration=state.steps, next_attempt=attempt + 1,
                    delay_seconds=delay,
                )  # fmt: skip
                self._sleep(delay)
                continue

            self.recorder.emit(
                EventType.MODEL_RESPONSE_RECEIVED,
                iteration=state.steps,
                attempt=attempt,
                model=response.model,
                request_id=response.request_id,
                stop_reason=response.raw_stop_reason,
                tool_calls=len(response.tool_calls),
                text_chars=len(response.text),
                input_tokens=response.usage.input_tokens,
                output_tokens=response.usage.output_tokens,
                cache_creation_input_tokens=response.usage.cache_creation_input_tokens,
                cache_read_input_tokens=response.usage.cache_read_input_tokens,
                usage_source=response.usage.source,
                duration_ms=_ms(t0),
            )
            return response
        raise AssertionError("unreachable")  # pragma: no cover

    # ------------------------------------------------------------------ tools

    def _propose(self, state: SessionState, call: ToolCall) -> None:
        state.tool_calls_proposed += 1
        state.proposed_by_tool[call.name] += 1
        self.recorder.emit(
            EventType.TOOL_CALL_PROPOSED,
            iteration=state.steps,
            tool_use_id=call.id,
            tool=call.name,
            arguments=call.arguments,
        )

    def _reject(
        self, state: SessionState, call: ToolCall, category: RejectionCategory, code: str,
        message: str,
    ) -> ToolResult:  # fmt: skip
        state.reject(call.name, category, code)
        self.recorder.emit(
            EventType.TOOL_EXECUTION_REJECTED,
            iteration=state.steps,
            tool_use_id=call.id,
            tool=call.name,
            category=category.value,
            code=code,
            message=message,
        )
        return ToolResult.failure(code, message)

    def _handle_call(self, state: SessionState, call: ToolCall) -> ToolResult:
        validated = self.registry.validate(call.name, call.arguments)
        if isinstance(validated, ValidationFailure):
            self.recorder.emit(
                EventType.TOOL_AUTHORIZATION_EVALUATED, iteration=state.steps,
                tool_use_id=call.id, tool=call.name, stage="validation", allowed=False,
                reason=validated.code, detail=validated.message,
            )  # fmt: skip
            return self._reject(
                state, call, RejectionCategory.VALIDATION, validated.code, validated.message
            )

        decision = self.registry.authorize(validated)
        self.recorder.emit(
            EventType.TOOL_AUTHORIZATION_EVALUATED, iteration=state.steps, tool_use_id=call.id,
            tool=call.name, stage="access_policy", **decision.to_trace(),
        )  # fmt: skip
        if not decision.allowed:
            return self._reject(
                state, call, RejectionCategory.POLICY, decision.reason,
                f"access denied by harness policy: {decision.reason}"
                + (f" ({decision.detail})" if decision.detail else ""),
            )  # fmt: skip

        self.recorder.emit(
            EventType.TOOL_EXECUTION_STARTED, iteration=state.steps, tool_use_id=call.id,
            tool=call.name, path=decision.relative_path,
        )  # fmt: skip
        t0 = time.monotonic()
        result = self.registry.execute(validated, decision)
        state.tool_calls_executed += 1
        state.executed_by_tool[call.name] += 1
        if not result.ok:
            state.tool_failures += 1
        payload = result.to_model_payload()
        event: dict[str, Any] = {
            "iteration": state.steps,
            "tool_use_id": call.id,
            "tool": call.name,
            "status": "success" if result.ok else "error",
            "error_code": result.error_code,
            "result_chars": len(payload),
            "duration_ms": _ms(t0),
            "meta": result.trace_meta,
        }
        if self.config.tracing.store_source_content:
            event["result_payload"] = payload  # opt-in only; still redacted + truncated
        self.recorder.emit(EventType.TOOL_EXECUTION_COMPLETED, **event)
        return result

    # ------------------------------------------------------------------ helpers

    def _budget(
        self, state: SessionState, limit: str, value: int, maximum: int, **extra: Any
    ) -> None:
        self.recorder.emit(
            EventType.BUDGET_EXCEEDED, iteration=state.steps, limit=limit, value=value,
            maximum=maximum, **extra,
        )  # fmt: skip

    def _summary(
        self,
        state: SessionState,
        context: BuiltContext | None,
        revision: dict[str, Any],
        started_wall: datetime,
        duration: float,
        final_path: Path | None,
    ) -> dict[str, Any]:
        assert state.termination_reason is not None  # noqa: S101 - type narrowing
        run_dir = self.recorder.run_dir
        return {
            "run_id": state.run_id,
            "harness_version": HARNESS_VERSION,
            "started_at": started_wall.isoformat(timespec="seconds"),
            "duration_seconds": round(duration, 3),
            "termination_reason": state.termination_reason.value,
            "termination_detail": state.termination_detail,
            "provider": self.provider.name,
            "model_configured": self.provider.model,
            "models_reported": sorted(state.models_reported),
            "prompt": None if context is None else {
                "id": context.prompt_id,
                "version": context.prompt_version,
                "template_sha256": context.prompt_template_sha256,
                "rendered_sha256": context.rendered_system_sha256,
            },
            "config_sha256": self.config.fingerprint(),
            "exclusion_policy_version": EXCLUSION_POLICY_VERSION,
            "repository": {
                "project": self.config.project.name,
                "classification": self.config.repository.classification.value,
                "revision": revision,
            },
            "transmission_authorized": self.transmission_authorized,
            "search_backend": self.registry.search_backend(),
            "model_turns": state.steps,
            "model_requests": state.model_requests,
            "model_request_retries": state.retries,
            "tool_calls": {
                "proposed": state.tool_calls_proposed,
                "executed": state.tool_calls_executed,
                "rejected": state.tool_calls_rejected,
                "failed": state.tool_failures,
                "rejected_by_reason": dict(state.rejected_by_reason),
                "proposed_by_tool": dict(state.proposed_by_tool),
                "executed_by_tool": dict(state.executed_by_tool),
            },
            "tokens": {
                "input": state.input_tokens,
                "output": state.output_tokens,
                "cache_creation_input": state.cache_creation_input_tokens,
                "cache_read_input": state.cache_read_input_tokens,
                "total_counted_against_budget": state.tokens_used,
                "budget": self.config.agent.max_total_tokens,
                "source": state.usage_source_label(),
                "responses_without_usage": state.usage_missing_responses,
            },
            "cost": "not computed (no pricing data in harness)",
            "final_response_path": None if final_path is None else str(final_path),
            "events_path": None if run_dir is None else str(run_dir / "events.jsonl"),
        }  # fmt: skip


def _ms(t0: float) -> int:
    return int((time.monotonic() - t0) * 1000)
