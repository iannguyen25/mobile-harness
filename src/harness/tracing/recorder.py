"""Structured JSONL execution traces.

One directory per run:  <output_directory>/<run_id>/
    events.jsonl         one JSON object per line, append-only
    summary.json         written once at the end of the run
    final_response.md    the model's final answer (if any)

Every event carries: run_id, event_id, seq, timestamp, event_type, plus event fields.
All fields pass through `sanitize()` (redaction + length bounds) before being written.
"""

from __future__ import annotations

import contextlib
import json
import secrets
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from harness.tracing.redact import sanitize


class EventType:
    RUN_STARTED = "run_started"
    CONTEXT_CONSTRUCTED = "context_constructed"
    MODEL_REQUEST_PREPARED = "model_request_prepared"  # V0.1.1: once per turn
    MODEL_REQUEST_STARTED = "model_request_started"  # once per attempt
    MODEL_RESPONSE_RECEIVED = "model_response_received"
    MODEL_REQUEST_RETRY = "model_request_retry"
    TOOL_CALL_PROPOSED = "tool_call_proposed"
    TOOL_AUTHORIZATION_EVALUATED = "tool_authorization_evaluated"
    TOOL_EXECUTION_STARTED = "tool_execution_started"
    TOOL_EXECUTION_COMPLETED = "tool_execution_completed"
    TOOL_EXECUTION_REJECTED = "tool_execution_rejected"
    TOOL_EXECUTION_ABORTED = "tool_execution_aborted"  # V0.1.1
    ERROR_ENCOUNTERED = "error_encountered"
    BUDGET_EXCEEDED = "budget_exceeded"
    RUN_COMPLETED = "run_completed"


def new_run_id() -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{secrets.token_hex(4)}"


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


Listener = Callable[[dict[str, Any]], None]


class TraceRecorder:
    def __init__(
        self,
        run_id: str,
        output_directory: Path | None,
        listeners: list[Listener] | None = None,
    ) -> None:
        """output_directory=None disables file output (events still go to listeners)."""
        self.run_id = run_id
        self.run_dir = (output_directory / run_id) if output_directory else None
        self._seq = 0
        self._listeners = listeners or []
        self.events: list[dict[str, Any]] = []  # in-memory copy for tests / summary
        if self.run_dir is not None:
            self.run_dir.mkdir(parents=True, exist_ok=False)
            self._fh = (self.run_dir / "events.jsonl").open("a", encoding="utf-8")
        else:
            self._fh = None

    def emit(self, event_type: str, **fields: Any) -> dict[str, Any]:
        self._seq += 1
        event = {
            "run_id": self.run_id,
            "event_id": uuid.uuid4().hex,
            "seq": self._seq,
            "timestamp": utc_now(),
            "event_type": event_type,
            **{k: sanitize(v) for k, v in fields.items()},
        }
        self.events.append(event)
        if self._fh is not None:
            self._fh.write(json.dumps(event, ensure_ascii=False, sort_keys=False) + "\n")
            self._fh.flush()
        for listener in self._listeners:
            # A broken display listener must never break the run or the trace.
            with contextlib.suppress(Exception):
                listener(event)
        return event

    def write_json(self, name: str, payload: dict[str, Any]) -> Path | None:
        if self.run_dir is None:
            return None
        path = self.run_dir / name
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return path

    def write_text(self, name: str, text: str) -> Path | None:
        if self.run_dir is None:
            return None
        path = self.run_dir / name
        path.write_text(text, encoding="utf-8")
        return path

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None
