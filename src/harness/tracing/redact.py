"""Redaction applied to every string written to traces or printed to the terminal."""

from __future__ import annotations

import re
from typing import Any

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}"), "[REDACTED_ANTHROPIC_KEY]"),
    (re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), "[REDACTED_GOOGLE_KEY]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{16,}"), "Bearer [REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),
     "[REDACTED_JWT]"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
     "[REDACTED_PRIVATE_KEY]"),
    (re.compile(r"(?i)\b(api[_-]?key|secret|password|passwd|token)\b(\s*[:=]\s*)(['\"]?)[^\s'\",;]{6,}"),
     r"\1\2\3[REDACTED]"),
)  # fmt: skip

MAX_TRACE_STRING = 500


def redact_text(text: str) -> str:
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def sanitize(value: Any, max_len: int = MAX_TRACE_STRING) -> Any:
    """Redact and bound a JSON-like value for tracing."""
    if isinstance(value, str):
        cleaned = redact_text(value)
        if len(cleaned) > max_len:
            return cleaned[:max_len] + f"…[{len(cleaned) - max_len} chars truncated]"
        return cleaned
    if isinstance(value, dict):
        return {str(k): sanitize(v, max_len) for k, v in list(value.items())[:50]}
    if isinstance(value, (list, tuple)):
        return [sanitize(v, max_len) for v in list(value)[:50]]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return sanitize(repr(value), max_len)
