"""Tool primitives: structured results, the authorize/execute split, and the shared walker."""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Protocol

from pydantic import BaseModel, ConfigDict

from harness.config import ToolsConfig
from harness.policy import AccessDecision, AccessPolicy


class ToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


@dataclass
class ToolResult:
    """Structured result sent back to the model (as JSON) and summarized in traces."""

    ok: bool
    data: dict[str, Any] = field(default_factory=dict)
    error_code: str | None = None
    error_message: str | None = None
    # Metadata safe to trace (counts, sizes); never file contents.
    trace_meta: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def success(cls, data: dict[str, Any], **trace_meta: Any) -> ToolResult:
        return cls(ok=True, data=data, trace_meta=trace_meta)

    @classmethod
    def failure(cls, code: str, message: str, **trace_meta: Any) -> ToolResult:
        return cls(ok=False, error_code=code, error_message=message, trace_meta=trace_meta)

    def to_model_payload(self) -> str:
        if self.ok:
            body: dict[str, Any] = {"ok": True, **self.data}
        else:
            body = {"ok": False, "error": {"code": self.error_code, "message": self.error_message}}
        return json.dumps(body, ensure_ascii=False)


@dataclass(frozen=True)
class ToolContext:
    policy: AccessPolicy
    limits: ToolsConfig


class Tool(Protocol):
    name: ClassVar[str]
    description: ClassVar[str]
    args_model: ClassVar[type[ToolArgs]]

    def authorize(self, args: ToolArgs, ctx: ToolContext) -> AccessDecision: ...

    def execute(self, args: ToolArgs, decision: AccessDecision, ctx: ToolContext) -> ToolResult: ...


# ---------------------------------------------------------------------------- walker


@dataclass(frozen=True)
class WalkEntry:
    rel_path: str
    kind: str  # "file" | "dir" | "symlink" | "other"
    size: int | None
    depth: int


@dataclass
class WalkStats:
    excluded: int = 0
    unreadable: int = 0


def walk(
    policy: AccessPolicy, start: Path, max_depth: int, stats: WalkStats
) -> Iterator[WalkEntry]:
    """Deterministic, policy-filtered, breadth-agnostic depth-first walk.

    - never follows symbolic links (they are yielded as kind="symlink" and not descended)
    - skips any entry whose name matches the exclusion policy (counted, not named)
    - entries sorted by name for reproducibility
    """

    def _walk(directory: Path, depth: int) -> Iterator[WalkEntry]:
        try:
            with os.scandir(directory) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            stats.unreadable += 1
            return
        for entry in entries:
            if policy.is_excluded_name(entry.name) is not None:
                stats.excluded += 1
                continue
            path = Path(entry.path)
            rel = policy.relative(path)
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                stats.unreadable += 1
                continue
            if stat.S_ISLNK(st.st_mode):
                yield WalkEntry(rel, "symlink", None, depth)
            elif stat.S_ISDIR(st.st_mode):
                yield WalkEntry(rel, "dir", None, depth)
                if depth < max_depth:
                    yield from _walk(path, depth + 1)
            elif stat.S_ISREG(st.st_mode):
                yield WalkEntry(rel, "file", st.st_size, depth)
            else:
                yield WalkEntry(rel, "other", None, depth)

    yield from _walk(start, 1)


def is_probably_binary(path: Path, sample: bytes) -> bool:
    from harness.policy.exclusions import BINARY_EXTENSIONS

    if path.suffix.lower() in BINARY_EXTENSIONS:
        return True
    if b"\x00" in sample:
        return True
    try:
        sample.decode("utf-8")
    except UnicodeDecodeError as exc:
        # A multi-byte character cut at the sample boundary is not evidence of binary data.
        return exc.start < len(sample) - 4
    return False
