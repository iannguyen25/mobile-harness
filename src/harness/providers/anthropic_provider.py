"""Anthropic Messages API provider (native tool use, manual loop).

Decisions:
  - SDK retries are disabled (max_retries=0); the agent loop owns bounded retries so every
    attempt is visible in the trace.
  - `thinking` is not sent. Current Opus models run adaptive thinking by default; thinking
    blocks are returned and appended back verbatim via `assistant_content`.
  - `tool_choice` is not sent (defaults to auto). Forced tool choice is rejected by some
    current models.
  - Server-side refusal fallbacks are NOT enabled: a silent switch to a different model would
    break run reproducibility. A refusal terminates the run with reason `model_refusal`.
  - The API key is read by the SDK from the environment and never handled here.
"""

from __future__ import annotations

from typing import Any

import anthropic

from harness.providers.base import (
    ModelRequest,
    ModelResponse,
    PreparedRequest,
    ProviderError,
    ProviderErrorKind,
    StopReason,
    TokenUsage,
    ToolCall,
)
from harness.tracing.redact import redact_text

_STOP_MAP = {
    "end_turn": StopReason.END_TURN,
    "tool_use": StopReason.TOOL_USE,
    "max_tokens": StopReason.MAX_TOKENS,
    "refusal": StopReason.REFUSAL,
}


class AnthropicProvider:
    name = "anthropic"
    transmits_externally = True

    def __init__(
        self,
        model: str,
        timeout_seconds: float,
        effort: str | None = None,
        http_client: Any = None,  # tests only: DefaultHttpxClient with a mock transport
    ) -> None:
        self.model = model
        self.effort = effort
        extra: dict[str, Any] = {"http_client": http_client} if http_client is not None else {}
        self._client = anthropic.Anthropic(timeout=timeout_seconds, max_retries=0, **extra)

    def prepare(self, request: ModelRequest) -> PreparedRequest:
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": request.max_output_tokens,
            "system": request.system,
            "messages": list(request.messages),  # snapshot of the history at this turn
            "tools": request.tools,
        }
        if self.effort:
            params["output_config"] = {"effort": self.effort}
        return PreparedRequest(request=request, params=params)

    def complete(self, prepared: PreparedRequest) -> ModelResponse:
        try:
            message = self._client.messages.create(**prepared.params)
        except anthropic.APITimeoutError as exc:  # subclass of APIConnectionError: check first
            raise ProviderError(ProviderErrorKind.TIMEOUT, "request timed out") from exc
        except anthropic.APIConnectionError as exc:
            raise ProviderError(ProviderErrorKind.TRANSIENT, "connection error") from exc
        except anthropic.RateLimitError as exc:
            raise ProviderError(ProviderErrorKind.TRANSIENT, "rate limited", 429) from exc
        except anthropic.APIStatusError as exc:
            status = exc.status_code
            kind = (
                ProviderErrorKind.TRANSIENT
                if status >= 500 or status == 408
                else ProviderErrorKind.FATAL
            )
            raise ProviderError(kind, _safe_message(exc), status) from exc

        tool_calls: list[ToolCall] = []
        texts: list[str] = []
        for block in message.content:
            if block.type == "tool_use":
                tool_calls.append(ToolCall(id=block.id, name=block.name, arguments=block.input))
            elif block.type == "text":
                texts.append(block.text)

        usage = message.usage
        return ModelResponse(
            stop_reason=_STOP_MAP.get(message.stop_reason or "", StopReason.OTHER),
            raw_stop_reason=message.stop_reason,
            text="\n".join(texts),
            tool_calls=tool_calls,
            usage=TokenUsage(
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cache_creation_input_tokens=getattr(usage, "cache_creation_input_tokens", None),
                cache_read_input_tokens=getattr(usage, "cache_read_input_tokens", None),
                source="api",
            ),
            assistant_content=list(message.content),  # appended back verbatim
            model=message.model,
            request_id=getattr(message, "_request_id", None),
        )


def _safe_message(exc: anthropic.APIStatusError) -> str:
    error_type = getattr(exc, "type", None) or "api_error"
    return redact_text(f"HTTP {exc.status_code} {error_type}")
