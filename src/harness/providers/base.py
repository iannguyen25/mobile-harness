"""Minimal provider interface.

Conversation history uses the Anthropic Messages wire shape (role + content blocks), which
is the only provider implemented in V0.1. A future provider translates to/from this shape
inside its own `prepare()`/`complete()`; the agent loop does not change.

Each model turn is split in two steps (V0.1.1) so the trace can describe what is actually
transmitted, not what the loop intended to send:

    prepare(request)  -> PreparedRequest   exact provider payload, built once per turn
    complete(prepared) -> ModelResponse     one attempt; retried attempts reuse the same payload

`transmits_externally` declares whether `complete()` sends data outside this process. The agent
treats any provider that does not declare `False` as external (fail-closed).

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
class PreparedRequest:
    """The exact payload a provider will hand to its transport, built once per turn.

    `params` is provider-specific. For both built-in providers it is the keyword arguments of
    the Anthropic Messages API call (`model`, `max_tokens`, `system`, `messages`, `tools`, ...).
    """

    request: ModelRequest
    params: dict[str, Any]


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
    transmits_externally: bool

    def prepare(self, request: ModelRequest) -> PreparedRequest:
        """Build the exact outgoing payload. Must not perform I/O."""
        ...

    def complete(self, prepared: PreparedRequest) -> ModelResponse:
        """One model request attempt. Raises ProviderError; never retries internally."""
        ...


def provider_transmits_externally(provider: object) -> bool:
    """Fail-closed: only an explicit `transmits_externally = False` counts as local."""
    return getattr(provider, "transmits_externally", True) is not False
