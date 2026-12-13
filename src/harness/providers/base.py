"""Minimal provider interface.

Conversation history uses the Anthropic Messages wire shape (role + content blocks), which
is the only provider implemented in V0.1. A future provider translates to/from this shape
inside its own `complete()`; the agent loop does not change.

`ModelResponse.assistant_content` is opaque to the loop: it is appended back to history
verbatim so provider-specific blocks (e.g. thinking blocks with signatures) are preserved
exactly as received.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol


class StopReason(StrEnum):
    END_TURN = "end_turn"
    TOOL_USE = "tool_use"
    MAX_TOKENS = "max_tokens"
    REFUSAL = "refusal"
    OTHER = "other"


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: Any  # whatever the model produced; validated by the registry, not here


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_creation_input_tokens: int | None = None
    cache_read_input_tokens: int | None = None
    source: str = "api"  # "api" (reported by provider) | "mock" | "unavailable"

    @property
    def total_input(self) -> int | None:
        if self.input_tokens is None:
            return None
        return (
            self.input_tokens
            + (self.cache_creation_input_tokens or 0)
            + (self.cache_read_input_tokens or 0)
        )


@dataclass(frozen=True)
class ModelRequest:
    system: str
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]]
    max_output_tokens: int


@dataclass(frozen=True)
class ModelResponse:
    stop_reason: StopReason
    raw_stop_reason: str | None
    text: str
    tool_calls: list[ToolCall]
    usage: TokenUsage
    assistant_content: list[Any]
    model: str
    request_id: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class ProviderErrorKind(StrEnum):
    TRANSIENT = "transient"  # rate limit, overload, 5xx, connection reset -> retry
    TIMEOUT = "timeout"  # request timeout -> retry
    FATAL = "fatal"  # auth, bad request, not found, context too large -> stop


class ProviderError(Exception):
    def __init__(self, kind: ProviderErrorKind, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.status = status

    @property
    def retryable(self) -> bool:
        return self.kind in (ProviderErrorKind.TRANSIENT, ProviderErrorKind.TIMEOUT)


class LLMProvider(Protocol):
    name: str
    model: str

    def complete(self, request: ModelRequest) -> ModelResponse:
        """One model request. Raises ProviderError; never retries internally."""
        ...
