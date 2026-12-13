"""Tool registry: the only tools the model can see or call.

Dispatch is split into three explicit phases so the agent loop can trace each one and so no
filesystem operation ever runs before authorization:

    validate(name, raw_input)  -> unknown tool / malformed arguments are rejected here
    authorize(call)            -> AccessPolicy decision (deterministic, fail-closed)
    execute(call)              -> runs only if authorize() allowed
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from harness.policy import AccessDecision
from harness.tools.base import Tool, ToolArgs, ToolContext, ToolResult
from harness.tools.list_files import ListFilesTool
from harness.tools.read_file import ReadFileTool
from harness.tools.search_code import SearchCodeTool


@dataclass(frozen=True)
class ValidatedCall:
    tool: Tool
    args: ToolArgs


@dataclass(frozen=True)
class ValidationFailure:
    code: str  # "unknown_tool" | "invalid_arguments"
    message: str


class ToolRegistry:
    def __init__(self, tools: list[Tool], ctx: ToolContext) -> None:
        names = [t.name for t in tools]
        if len(set(names)) != len(names):
            raise ValueError("duplicate tool names")
        self._tools = {t.name: t for t in tools}
        self.ctx = ctx

    @classmethod
    def default(cls, ctx: ToolContext, search_backend: str = "auto") -> ToolRegistry:
        return cls([ListFilesTool(), ReadFileTool(), SearchCodeTool(search_backend)], ctx)  # type: ignore[arg-type]

    @property
    def names(self) -> list[str]:
        return list(self._tools)

    def search_backend(self) -> str:
        tool = self._tools.get("search_code")
        return getattr(tool, "backend", "n/a")

    def search_backend_version(self) -> str | None:
        tool = self._tools.get("search_code")
        return getattr(tool, "backend_version", None)

    def api_schemas(self) -> list[dict[str, Any]]:
        """Provider-neutral tool definitions (name, description, JSON schema)."""
        schemas = []
        for tool in self._tools.values():
            schema = tool.args_model.model_json_schema()
            _strip_titles(schema)
            schemas.append(
                {"name": tool.name, "description": tool.description, "input_schema": schema}
            )
        return schemas

    # ------------------------------------------------------------------ phases

    def validate(self, name: str, raw_input: Any) -> ValidatedCall | ValidationFailure:
        tool = self._tools.get(name)
        if tool is None:
            return ValidationFailure(
                "unknown_tool", f"unknown tool '{name}'. Available: {', '.join(self.names)}"
            )
        if not isinstance(raw_input, dict):
            return ValidationFailure("invalid_arguments", "tool input must be a JSON object")
        try:
            args = tool.args_model.model_validate(raw_input)
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in e['loc']) or '<input>'}: {e['msg']}"
                for e in exc.errors()
            )
            return ValidationFailure("invalid_arguments", problems[:500])
        return ValidatedCall(tool=tool, args=args)

    def authorize(self, call: ValidatedCall) -> AccessDecision:
        try:
            return call.tool.authorize(call.args, self.ctx)
        except Exception as exc:  # fail closed
            return AccessDecision(False, "authorization_error", type(exc).__name__)

    def execute(self, call: ValidatedCall, decision: AccessDecision) -> ToolResult:
        if not decision.allowed:  # belt and braces: never execute a denied call
            return ToolResult.failure("access_denied", decision.reason)
        try:
            return call.tool.execute(call.args, decision, self.ctx)
        except Exception as exc:
            return ToolResult.failure("tool_internal_error", type(exc).__name__)


def _strip_titles(node: Any) -> None:
    if isinstance(node, dict):
        node.pop("title", None)
        for value in node.values():
            _strip_titles(value)
    elif isinstance(node, list):
        for value in node:
            _strip_titles(value)
