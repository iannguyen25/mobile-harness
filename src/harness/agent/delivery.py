"""Delivery evidence, computed from the exact prepared provider payload (V0.1.1).

What this module answers, per prepared request:
  - which tool results this request delivers (ordered tool_use_ids of the tool_result blocks
    that follow the last assistant message in the *prepared* payload, i.e. what the provider
    will transmit, not what the loop intended to send);
  - which configured markers occur in those tool results, and separately which occur in any
    other part of the payload (system prompt, task, assistant blocks incl. tool_use inputs).

What it deliberately does NOT do:
  - store content or marker values: only marker identifiers and presence are returned;
  - claim the model read, understood or acted on a marker. Presence in a prepared payload only
    means the bytes were part of a request; whether the request was transmitted and accepted is
    recorded separately (model_request_started / model_response_received).

Markers are matched as plain substrings of the exact strings prepared for transmission, before
any trace sanitization or truncation. Tool-result content is JSON text, so marker values must
not contain characters that JSON escapes (enforced by config validation).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class DeliveryEvidence:
    tool_result_ids: list[str]
    tool_result_count_total: int
    markers_in_tool_results: dict[str, list[str]] | None = None  # tool_use_id -> marker ids
    markers_in_other_content: list[str] | None = None
    unreadable_tool_results: list[str] = field(default_factory=list)


def _get(obj: Any, key: str) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key)
    return getattr(obj, key, None)


def _plain(obj: Any) -> Any:
    """JSON-compatible view of provider objects (SDK blocks are pydantic models)."""
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    if isinstance(obj, Mapping):
        return {str(k): _plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_plain(v) for v in obj]
    return obj


def _blocks(message: Any) -> list[Any]:
    content = _get(message, "content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return list(content or [])


def _tool_result_text(content: Any) -> str | None:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [_get(b, "text") for b in content if _get(b, "type") == "text"]
        if all(isinstance(p, str) for p in parts):
            return "".join(parts)
    return None


def _present(text: str, markers: Mapping[str, str]) -> list[str]:
    # Sorted so the evidence does not depend on config key order.
    return sorted(marker_id for marker_id, value in markers.items() if value in text)


def analyze_prepared(params: Mapping[str, Any], markers: Mapping[str, str]) -> DeliveryEvidence:
    messages = list(params.get("messages") or [])
    last_assistant = max(
        (i for i, m in enumerate(messages) if _get(m, "role") == "assistant"), default=-1
    )

    new_results: list[tuple[str, Any]] = []
    total = 0
    other_parts: list[Any] = [params.get("system")]
    for index, message in enumerate(messages):
        for block in _blocks(message):
            if _get(block, "type") == "tool_result":
                total += 1
                if index > last_assistant:
                    new_results.append((str(_get(block, "tool_use_id")), _get(block, "content")))
            else:
                other_parts.append(_plain(block))

    evidence_ids = [tool_use_id for tool_use_id, _ in new_results]
    if not markers:
        return DeliveryEvidence(evidence_ids, total)

    in_results: dict[str, list[str]] = {}
    unreadable: list[str] = []
    for tool_use_id, content in new_results:
        text = _tool_result_text(content)
        if text is None:  # non-text tool_result content: report, never guess
            unreadable.append(tool_use_id)
            continue
        in_results[tool_use_id] = _present(text, markers)
    other_text = json.dumps(other_parts, ensure_ascii=False, default=str)
    return DeliveryEvidence(
        tool_result_ids=evidence_ids,
        tool_result_count_total=total,
        markers_in_tool_results=in_results,
        markers_in_other_content=_present(other_text, markers),
        unreadable_tool_results=unreadable,
    )
