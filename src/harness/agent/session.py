"""Mutable state of one investigation run. Plain data; no behaviour beyond bookkeeping."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from harness.providers import TokenUsage


class TerminationReason(StrEnum):
    COMPLETED = "completed"
    EMPTY_RESPONSE = "empty_response"
    MAX_STEPS_EXCEEDED = "max_steps_exceeded"
    MAX_TOOL_CALLS_EXCEEDED = "max_tool_calls_exceeded"
    TOKEN_BUDGET_EXCEEDED = "token_budget_exceeded"  # noqa: S105 - not a secret
    OUTPUT_TRUNCATED = "output_truncated"
    MODEL_REFUSAL = "model_refusal"
    UNEXPECTED_STOP_REASON = "unexpected_stop_reason"
    PROVIDER_ERROR = "provider_error"
    INTERRUPTED = "interrupted"
    INTERNAL_ERROR = "internal_error"
    # V0.1.1: an external provider was supplied without operator authorization (core check).
    TRANSMISSION_NOT_AUTHORIZED = "transmission_not_authorized"


# Loop termination describes how the agent loop ended. It says nothing about whether the
# investigation is correct; no task-outcome evaluation exists in the harness (V0.1.1).
TASK_OUTCOME_NOT_EVALUATED = "not_evaluated"


class RejectionCategory(StrEnum):
    VALIDATION = "validation"  # unknown tool, malformed arguments
    POLICY = "policy"  # access policy denied
    BUDGET = "budget"  # tool-call or token budget exhausted before execution
    RESPONSE_STATE = "response_state"  # tool_use blocks in a response whose stop_reason != tool_use


@dataclass
class SessionState:
    run_id: str
    messages: list[dict[str, Any]] = field(default_factory=list)
    steps: int = 0  # completed model turns
    model_requests: int = 0  # API attempts, including retries
    retries: int = 0
    tool_calls_proposed: int = 0
    tool_calls_executed: int = 0
    tool_calls_rejected: int = 0
    tool_failures: int = 0  # executed, but the tool returned ok=false
    # Proposed calls neither executed nor rejected because the run stopped mid-batch
    # (operator interrupt or internal error). Split by whether execution had started.
    tool_calls_aborted_started: int = 0
    tool_calls_aborted_not_started: int = 0
    # Calls of the batch currently being processed, by position: finished / execution started.
    batch: list[Any] = field(default_factory=list)
    batch_finished: set[int] = field(default_factory=set)
    batch_started: set[int] = field(default_factory=set)
    rejected_by_reason: Counter[str] = field(default_factory=Counter)
    proposed_by_tool: Counter[str] = field(default_factory=Counter)
    executed_by_tool: Counter[str] = field(default_factory=Counter)
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    usage_sources: set[str] = field(default_factory=set)
    usage_missing_responses: int = 0
    models_reported: set[str] = field(default_factory=set)
    final_text: str | None = None
    termination_reason: TerminationReason | None = None
    termination_detail: str = ""

    @property
    def tool_calls_aborted(self) -> int:
        return self.tool_calls_aborted_started + self.tool_calls_aborted_not_started

    @property
    def accounting_invariant_holds(self) -> bool:
        """proposed = executed + rejected + aborted (defined for finalised runs)."""
        return self.tool_calls_proposed == (
            self.tool_calls_executed + self.tool_calls_rejected + self.tool_calls_aborted
        )

    @property
    def tokens_used(self) -> int:
        return (
            self.input_tokens
            + self.cache_creation_input_tokens
            + self.cache_read_input_tokens
            + self.output_tokens
        )

    def add_usage(self, usage: TokenUsage) -> None:
        if usage.input_tokens is None or usage.output_tokens is None:
            self.usage_missing_responses += 1
            self.usage_sources.add("unavailable")
            return
        self.usage_sources.add(usage.source)
        self.input_tokens += usage.input_tokens
        self.output_tokens += usage.output_tokens
        self.cache_creation_input_tokens += usage.cache_creation_input_tokens or 0
        self.cache_read_input_tokens += usage.cache_read_input_tokens or 0

    def reject(self, tool_name: str, category: RejectionCategory, code: str) -> None:
        self.tool_calls_rejected += 1
        self.rejected_by_reason[f"{category.value}:{code}"] += 1

    def usage_source_label(self) -> str:
        if not self.usage_sources:
            return "none"
        if self.usage_sources == {"api"}:
            return "api_reported"
        if self.usage_sources == {"mock"}:
            return "mock_scripted"
        return "partial:" + ",".join(sorted(self.usage_sources))
