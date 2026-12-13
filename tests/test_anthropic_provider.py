"""Offline tests of the Anthropic provider adapter: real SDK types, no network.

The SDK client's `messages.create` is replaced with a fake that records kwargs and returns
a real `anthropic.types.Message` (or raises real SDK exceptions). This verifies request
shape, response parsing and error classification — not live API behaviour.
"""

from __future__ import annotations

from typing import Any

import anthropic
import httpx2
import pytest
from anthropic.types import Message

from harness.providers import ModelRequest, ProviderError, ProviderErrorKind, StopReason
from harness.providers.anthropic_provider import AnthropicProvider

REQUEST = ModelRequest(
    system="sys",
    messages=[{"role": "user", "content": "task"}],
    tools=[{"name": "read_file", "description": "d", "input_schema": {"type": "object"}}],
    max_output_tokens=4096,
)


def make_message(**over: Any) -> Message:
    data = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": [
            {"type": "thinking", "thinking": "", "signature": "sig-abc"},
            {"type": "text", "text": "Let me read it."},
            {"type": "tool_use", "id": "toolu_1", "name": "read_file", "input": {"path": "a"}},
            {"type": "tool_use", "id": "toolu_2", "name": "list_files", "input": {}},
        ],
        "stop_reason": "tool_use",
        "stop_sequence": None,
        "usage": {"input_tokens": 120, "output_tokens": 40, "cache_read_input_tokens": 7},
    }
    data.update(over)
    return Message.model_validate(data)


class FakeMessages:
    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.kwargs: dict[str, Any] | None = None

    def create(self, **kwargs: Any) -> Message:
        self.kwargs = kwargs
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def provider_with(
    outcome: Any, effort: str | None = "medium"
) -> tuple[AnthropicProvider, FakeMessages]:
    provider = AnthropicProvider("claude-opus-5-5", timeout_seconds=30, effort=effort)
    fake = FakeMessages(outcome)
    provider._client = type("C", (), {"messages": fake})()  # type: ignore[assignment]
    return provider, fake


def test_client_retries_disabled_and_timeout_set() -> None:
    provider = AnthropicProvider("m", timeout_seconds=12.5)
    assert provider._client.max_retries == 0
    assert provider._client.timeout == 12.5


def test_request_shape() -> None:
    provider, fake = provider_with(make_message())
    provider.complete(provider.prepare(REQUEST))
    assert fake.kwargs is not None
    assert fake.kwargs["model"] == "claude-opus-5-5"
    assert fake.kwargs["max_tokens"] == 4096
    assert fake.kwargs["system"] == "sys"
    assert fake.kwargs["tools"] == REQUEST.tools
    assert fake.kwargs["output_config"] == {"effort": "medium"}
    for forbidden in ("tool_choice", "thinking", "temperature", "fallbacks", "betas"):
        assert forbidden not in fake.kwargs


def test_effort_omitted_when_unset() -> None:
    provider, fake = provider_with(make_message(), effort=None)
    provider.complete(provider.prepare(REQUEST))
    assert "output_config" not in (fake.kwargs or {})


def test_response_parsing_preserves_blocks_and_ids() -> None:
    message = make_message()
    provider, _ = provider_with(message)
    response = provider.complete(provider.prepare(REQUEST))
    assert response.stop_reason == StopReason.TOOL_USE
    assert [(c.id, c.name, c.arguments) for c in response.tool_calls] == [
        ("toolu_1", "read_file", {"path": "a"}),
        ("toolu_2", "list_files", {}),
    ]
    assert response.text == "Let me read it."
    # Assistant content is the SDK's own block list, verbatim (thinking signature preserved).
    assert response.assistant_content == list(message.content)
    assert response.assistant_content[0].signature == "sig-abc"
    assert response.usage.input_tokens == 120 and response.usage.output_tokens == 40
    assert response.usage.cache_read_input_tokens == 7
    assert response.usage.source == "api"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("end_turn", StopReason.END_TURN), ("max_tokens", StopReason.MAX_TOKENS),
     ("refusal", StopReason.REFUSAL), ("pause_turn", StopReason.OTHER)],
)  # fmt: skip
def test_stop_reason_mapping(raw: str, expected: StopReason) -> None:
    provider, _ = provider_with(
        make_message(stop_reason=raw, content=[{"type": "text", "text": "x"}])
    )
    assert provider.complete(provider.prepare(REQUEST)).stop_reason == expected


def _status_error(cls: type[anthropic.APIStatusError], status: int) -> anthropic.APIStatusError:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx2.Response(status, request=request)
    return cls("error sk-ant-api03-SECRETSHOULDNOTLEAK", response=response, body=None)


@pytest.mark.parametrize(
    ("error", "kind", "status"),
    [
        (_status_error(anthropic.RateLimitError, 429), ProviderErrorKind.TRANSIENT, 429),
        (_status_error(anthropic.InternalServerError, 500), ProviderErrorKind.TRANSIENT, 500),
        (_status_error(anthropic.APIStatusError, 529), ProviderErrorKind.TRANSIENT, 529),
        (_status_error(anthropic.AuthenticationError, 401), ProviderErrorKind.FATAL, 401),
        (_status_error(anthropic.BadRequestError, 400), ProviderErrorKind.FATAL, 400),
        (_status_error(anthropic.NotFoundError, 404), ProviderErrorKind.FATAL, 404),
    ],
)
def test_status_error_classification(error, kind, status) -> None:
    provider, _ = provider_with(error)
    with pytest.raises(ProviderError) as info:
        provider.complete(provider.prepare(REQUEST))
    assert info.value.kind == kind
    assert info.value.status == status
    assert "SECRETSHOULDNOTLEAK" not in str(info.value)  # SDK message text is not propagated


def test_timeout_and_connection_errors() -> None:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    provider, _ = provider_with(anthropic.APITimeoutError(request))
    with pytest.raises(ProviderError) as info:
        provider.complete(provider.prepare(REQUEST))
    assert info.value.kind == ProviderErrorKind.TIMEOUT and info.value.retryable

    provider, _ = provider_with(anthropic.APIConnectionError(request=request))
    with pytest.raises(ProviderError) as info:
        provider.complete(provider.prepare(REQUEST))
    assert info.value.kind == ProviderErrorKind.TRANSIENT and info.value.retryable


def test_agent_loop_over_real_sdk_with_mock_transport(config, tmp_path, monkeypatch) -> None:
    """Full loop through the real SDK serializer; HTTP is answered by a local MockTransport."""
    import json

    from harness.agent import Agent, TerminationReason
    from harness.policy import AccessPolicy
    from harness.tools import ToolContext, ToolRegistry
    from harness.tracing import TraceRecorder

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-dummy-key")
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    bodies: list[dict] = []
    replies = [
        {
            "content": [
                {"type": "thinking", "thinking": "", "signature": "sig-1"},
                {"type": "tool_use", "id": "toolu_A", "name": "read_file",
                 "input": {"path": "lib/src/di/injector.dart"}},
                {"type": "tool_use", "id": "toolu_B", "name": "read_file", "input": {"path": ".env"}},
            ],
            "stop_reason": "tool_use",
        },
        {"content": [{"type": "text", "text": "## Summary\nok"}], "stop_reason": "end_turn"},
    ]  # fmt: skip

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/v1/messages"
        # anthropic SDK 2.x sends the API key as a bearer credential.
        assert request.headers.get("authorization") == "Bearer test-dummy-key"
        bodies.append(json.loads(request.content))
        reply = replies[len(bodies) - 1]
        return httpx2.Response(200, json={
            "id": f"msg_{len(bodies)}", "type": "message", "role": "assistant",
            "model": "claude-opus-5-5", "stop_sequence": None,
            "usage": {"input_tokens": 100, "output_tokens": 10}, **reply,
        })  # fmt: skip

    http_client = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))
    provider = AnthropicProvider("claude-opus-5-5", 30, "medium", http_client=http_client)
    registry = ToolRegistry.default(
        ToolContext(AccessPolicy(config.repository.path), config.tools), "python"
    )
    # V0.1.1: the core refuses external providers unless transmission is authorized.
    agent = Agent(config, provider, registry, TraceRecorder("sdk-run", tmp_path / "runs"),
                  sleep=lambda _s: None, record_repo_revision=False,
                  transmission_authorized=True)  # fmt: skip
    result = agent.run("task")

    assert result.termination_reason == TerminationReason.COMPLETED
    assert len(bodies) == 2
    first, second = bodies
    assert "tool_choice" not in first and "thinking" not in first
    assert [t["name"] for t in first["tools"]] == ["list_files", "read_file", "search_code"]
    # Second request: assistant turn echoed verbatim (incl. thinking signature), then results.
    assistant, results = second["messages"][1], second["messages"][2]
    assert assistant["role"] == "assistant"
    assert assistant["content"][0] == {"type": "thinking", "thinking": "", "signature": "sig-1"}
    assert [b["id"] for b in assistant["content"][1:]] == ["toolu_A", "toolu_B"]
    assert results["role"] == "user"
    assert [b["tool_use_id"] for b in results["content"]] == ["toolu_A", "toolu_B"]
    assert [b["is_error"] for b in results["content"]] == [False, True]
    assert "MOCK_SECRET" not in json.dumps(second)
    assert result.summary["tokens"]["source"] == "api_reported"
    assert result.summary["tokens"]["input"] == 200
