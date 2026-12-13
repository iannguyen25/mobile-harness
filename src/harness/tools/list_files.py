from __future__ import annotations

from typing import ClassVar

from pydantic import Field

from harness.policy import AccessDecision
from harness.tools.base import ToolArgs, ToolContext, ToolResult, WalkStats, walk


class ListFilesArgs(ToolArgs):
    path: str = Field(
        default=".", description="Repository-relative directory path. Use '.' for the root."
    )
    max_depth: int = Field(default=2, ge=1, le=20, description="Directory depth to descend.")
    max_entries: int = Field(default=100, ge=1, le=5000, description="Maximum entries returned.")


class ListFilesTool:
    name: ClassVar[str] = "list_files"
    description: ClassVar[str] = (
        "List files and directories inside the authorized repository. Paths are "
        "repository-relative. Generated, dependency-cache and sensitive entries are excluded "
        "by policy and only counted. Symbolic links are listed but never followed."
    )
    args_model: ClassVar[type[ToolArgs]] = ListFilesArgs

    def authorize(self, args: ListFilesArgs, ctx: ToolContext) -> AccessDecision:  # type: ignore[override]
        return ctx.policy.check(args.path)

    def execute(  # type: ignore[override]
        self, args: ListFilesArgs, decision: AccessDecision, ctx: ToolContext
    ) -> ToolResult:
        target = decision.absolute_path
        if target is None:  # never happens for an allowed decision; fail closed
            return ToolResult.failure("access_denied", "no authorized path")
        if not target.exists():
            return ToolResult.failure("not_found", f"directory not found: {decision.relative_path}")
        if not target.is_dir():
            return ToolResult.failure(
                "not_a_directory", f"not a directory: {decision.relative_path}"
            )

        depth = min(args.max_depth, ctx.limits.max_list_depth)
        limit = min(args.max_entries, ctx.limits.max_list_entries)
        stats = WalkStats()
        entries: list[dict[str, object]] = []
        truncated = False
        for entry in walk(ctx.policy, target, depth, stats):
            if len(entries) >= limit:
                truncated = True
                break
            item: dict[str, object] = {"path": entry.rel_path, "type": entry.kind}
            if entry.size is not None:
                item["size_bytes"] = entry.size
            entries.append(item)

        data = {
            "path": decision.relative_path,
            "effective_max_depth": depth,
            "entries": entries,
            "returned": len(entries),
            "truncated": truncated,
            "excluded_by_policy": stats.excluded,
        }
        if depth < args.max_depth or limit < args.max_entries:
            data["note"] = "requested limits were capped by harness configuration"
        return ToolResult.success(
            data, returned=len(entries), truncated=truncated, excluded=stats.excluded
        )
