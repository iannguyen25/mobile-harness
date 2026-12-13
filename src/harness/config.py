"""Typed workspace configuration: YAML -> env expansion -> Pydantic validation.

Validation happens before any run starts. Secrets (API keys) are never part of the
config; they are read from the environment by the provider.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

_ENV_PATTERN = re.compile(r"\$\{([A-Z_][A-Z0-9_]*)\}")


class ConfigError(Exception):
    """Raised when the configuration cannot be loaded or is invalid."""


class Classification(StrEnum):
    SYNTHETIC = "synthetic"
    PROPRIETARY = "proprietary"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ProjectConfig(_Strict):
    name: str = Field(min_length=1, max_length=100)
    type: str = Field(min_length=1, max_length=50)


class RepositoryConfig(_Strict):
    path: Path
    access: Literal["read_only"]
    # Required, no default: the operator must state what kind of code this is.
    classification: Classification

    @field_validator("path")
    @classmethod
    def _validate_root(cls, value: Path) -> Path:
        if "\x00" in str(value):
            raise ValueError("repository path contains a NUL byte")
        expanded = value.expanduser()
        if not expanded.is_absolute():
            raise ValueError("repository.path must be an absolute path")
        if not expanded.exists():
            raise ValueError(f"repository.path does not exist: {expanded}")
        if not expanded.is_dir():
            raise ValueError(f"repository.path is not a directory: {expanded}")
        resolved = expanded.resolve(strict=True)
        if resolved == Path(resolved.anchor):
            raise ValueError("repository.path must not be the filesystem root")
        if resolved == Path.home().resolve():
            raise ValueError("repository.path must not be the home directory")
        if not os.access(resolved, os.R_OK | os.X_OK):
            raise ValueError(f"repository.path is not readable: {resolved}")
        return resolved


class AgentConfig(_Strict):
    provider: Literal["anthropic", "mock"]
    model: str = Field(min_length=1, max_length=200)
    max_steps: int = Field(ge=1, le=200)
    max_tool_calls: int = Field(ge=1, le=1000)
    max_output_tokens_per_request: int = Field(ge=256, le=128_000)
    max_total_tokens: int = Field(ge=1_000, le=10_000_000)
    request_timeout_seconds: float = Field(default=120.0, gt=0, le=1800)
    max_retries: int = Field(default=2, ge=0, le=5)
    retry_base_delay_seconds: float = Field(default=1.0, ge=0, le=60)
    # None -> parameter omitted (model default). Recorded in traces either way.
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None

    @model_validator(mode="after")
    def _check_budgets(self) -> AgentConfig:
        if self.max_output_tokens_per_request > self.max_total_tokens:
            raise ValueError("max_output_tokens_per_request must be <= max_total_tokens")
        return self


class ToolsConfig(_Strict):
    max_file_size_kb: int = Field(ge=1, le=10_240)
    max_read_lines: int = Field(ge=1, le=5_000)
    max_search_results: int = Field(ge=1, le=1_000)
    timeout_seconds: float = Field(gt=0, le=120)
    max_list_entries: int = Field(default=200, ge=1, le=5_000)
    max_list_depth: int = Field(default=4, ge=1, le=20)
    max_line_chars: int = Field(default=2_000, ge=80, le=20_000)
    # Operator-supplied additional exclusions (fnmatch, case-insensitive, per path component).
    extra_excluded_patterns: tuple[str, ...] = ()

    @field_validator("extra_excluded_patterns")
    @classmethod
    def _validate_patterns(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for pattern in value:
            if not pattern or "/" in pattern or "\x00" in pattern:
                raise ValueError(
                    f"invalid exclusion pattern {pattern!r}: must be a non-empty single "
                    "path-component pattern (no '/')"
                )
        return value


_MARKER_ID = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


class TracingConfig(_Strict):
    enabled: bool = True
    output_directory: Path = Path("runs")
    store_source_content: bool = False
    # Delivery-evidence markers (V0.1.1): identifier -> literal text. Each prepared request
    # records which identifiers occur in the tool results it delivers and in its other content.
    # Values are never written to traces; only identifiers and presence are.
    markers: dict[str, str] = Field(default_factory=dict)

    @field_validator("markers")
    @classmethod
    def _validate_markers(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > 20:
            raise ValueError("at most 20 markers")
        for marker_id, text in value.items():
            if not _MARKER_ID.match(marker_id):
                raise ValueError(
                    f"invalid marker id {marker_id!r}: lowercase letters, digits, '_', "
                    "max 40 chars, starting with a letter"
                )
            # Values are matched against JSON text; reject characters JSON would escape.
            # The error message never includes the value itself.
            if not (1 <= len(text) <= 200):
                raise ValueError(f"marker {marker_id!r}: value must be 1-200 characters")
            if any(ord(c) < 32 or c in '"\\' for c in text):
                raise ValueError(
                    f"marker {marker_id!r}: value must not contain control characters, "
                    "double quotes or backslashes"
                )
        return value


class WorkspaceConfig(_Strict):
    project: ProjectConfig
    repository: RepositoryConfig
    agent: AgentConfig
    tools: ToolsConfig
    tracing: TracingConfig = TracingConfig()

    def fingerprint(self) -> str:
        """Stable SHA-256 of the validated configuration (for trace reproducibility)."""
        payload = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _expand_env(node: Any, missing: list[str]) -> Any:
    if isinstance(node, dict):
        return {k: _expand_env(v, missing) for k, v in node.items()}
    if isinstance(node, list):
        return [_expand_env(v, missing) for v in node]
    if isinstance(node, str):

        def _sub(match: re.Match[str]) -> str:
            name = match.group(1)
            value = os.environ.get(name)
            if value is None or value == "":
                missing.append(name)
                return ""
            return value

        return _ENV_PATTERN.sub(_sub, node)
    return node


def load_config(path: Path, overrides: dict[str, Any] | None = None) -> WorkspaceConfig:
    """Load, expand and validate a workspace config. Raises ConfigError with readable details.

    `overrides` is a nested dict merged over the YAML before validation (used by the CLI
    for e.g. `--provider mock`).
    """
    if not path.is_file():
        raise ConfigError(f"config file not found: {path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"config is not valid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError("config root must be a mapping")

    if overrides:
        raw = _deep_merge(raw, overrides)

    # A relative repository.path is resolved against the config file's directory.
    repo = raw.get("repository")
    if isinstance(repo, dict) and isinstance(repo.get("path"), str):
        candidate = Path(repo["path"]).expanduser()
        if not candidate.is_absolute() and "${" not in repo["path"]:
            repo["path"] = str((path.parent / candidate).resolve())

    # The mock provider does not need a real model ID; avoid requiring ANTHROPIC_MODEL for it.
    agent = raw.get("agent")
    if isinstance(agent, dict) and agent.get("provider") == "mock":
        agent["model"] = "mock-scripted"

    missing: list[str] = []
    expanded = _expand_env(raw, missing)
    if missing:
        names = ", ".join(sorted(set(missing)))
        raise ConfigError(f"required environment variable(s) not set: {names}")

    try:
        return WorkspaceConfig.model_validate(expanded)
    except ValidationError as exc:
        lines = []
        for err in exc.errors():
            loc = ".".join(str(p) for p in err["loc"]) or "<root>"
            lines.append(f"  - {loc}: {err['msg']}")
        raise ConfigError("invalid configuration:\n" + "\n".join(lines)) from None


def _deep_merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged
