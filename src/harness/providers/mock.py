"""Deterministic scripted provider for tests and mocked scenarios.

A script is a list of steps. Each step is either a response:

    - stop_reason: tool_use
      text: "optional assistant text"
      tool_calls:
        - {id: call_1, name: read_file, input: {path: lib/main.dart}}
      usage: {input_tokens: 100, output_tokens: 20}     # optional

or an injected error:

    - error: {kind: transient, message: "overloaded", status: 529}

Requests made after the script is exhausted raise a FATAL ProviderError.
The provider records every request it receives (for assertions in tests).
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml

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


class MockProvider:
    name = "mock"
    transmits_externally = False  # scripted, in-process; nothing leaves the machine

    def __init__(self, steps: list[dict[str, Any]], model: str = "mock-scripted") -> None:
        self.model = model
        self._steps = list(steps)
        self._index = 0
        self.requests: list[ModelRequest] = []

    @classmethod
    def from_file(cls, path: Path) -> MockProvider:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        steps = data.get("steps") if isinstance(data, dict) else data
        if not isinstance(steps, list):
            raise ValueError(f"mock script {path} must contain a list of steps")
        return cls(steps)

    def prepare(self, request: ModelRequest) -> PreparedRequest:
        # Same payload shape as the Anthropic provider, so delivery evidence is comparable.
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": request.max_output_tokens,
            "system": request.system,
            "messages": list(request.messages),
            "tools": request.tools,
        }
        return PreparedRequest(request=request, params=params)

    def complete(self, prepared: PreparedRequest) -> ModelResponse:
        request = ModelRequest(
            system=prepared.params["system"],
            messages=prepared.params["messages"],
            tools=prepared.params["tools"],
            max_output_tokens=prepared.params["max_tokens"],
        )
        # Deep copy so later in-place mutation of history cannot alter what was recorded.
        self.requests.append(copy.deepcopy(request))
        if self._index >= len(self._steps):
            raise ProviderError(ProviderErrorKind.FATAL, "mock script exhausted")
        step = self._steps[self._index]
        self._index += 1

        if "error" in step:
            err = step["error"]
            raise ProviderError(
                ProviderErrorKind(err.get("kind", "transient")),
                err.get("message", "mock error"),
                err.get("status"),
            )

        text = step.get("text", "")
        calls = [
            ToolCall(id=c["id"], name=c["name"], arguments=c.get("input"))
            for c in step.get("tool_calls", [])
        ]
        content: list[dict[str, Any]] = []
        if text:
            content.append({"type": "text", "text": text})
        for call in calls:
            content.append(
                {"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments}
            )
        raw_stop = step.get("stop_reason", "tool_use" if calls else "end_turn")
        usage = step.get("usage", {})
        return ModelResponse(
            stop_reason=StopReason(raw_stop)
            if raw_stop in StopReason._value2member_map_
            else StopReason.OTHER,
            raw_stop_reason=raw_stop,
            text=text,
            tool_calls=calls,
            usage=TokenUsage(
                input_tokens=usage.get("input_tokens"),
                output_tokens=usage.get("output_tokens"),
                source="mock",
            ),
            assistant_content=content,
            model=self.model,
            request_id=f"mock-req-{self._index}",
        )
