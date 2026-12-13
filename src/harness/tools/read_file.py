from __future__ import annotations

import os
import stat
from typing import ClassVar

from pydantic import Field, model_validator

from harness.policy import AccessDecision
from harness.tools.base import ToolArgs, ToolContext, ToolResult, is_probably_binary


class ReadFileArgs(ToolArgs):
    path: str = Field(description="Repository-relative file path.")
    start_line: int = Field(default=1, ge=1, description="First line to return (1-based).")
    end_line: int | None = Field(
        default=None, ge=1, description="Last line to return (inclusive). Omit for max allowed."
    )

    @model_validator(mode="after")
    def _range(self) -> ReadFileArgs:
        if self.end_line is not None and self.end_line < self.start_line:
            raise ValueError("end_line must be >= start_line")
        return self


class ReadFileTool:
    name: ClassVar[str] = "read_file"
    description: ClassVar[str] = (
        "Read a text file from the authorized repository with 1-based line numbers. Use "
        "start_line/end_line for large files; the response reports truncation and the next "
        "line to request. Binary, oversized, sensitive and out-of-repository files are refused."
    )
    args_model: ClassVar[type[ToolArgs]] = ReadFileArgs

    def authorize(self, args: ReadFileArgs, ctx: ToolContext) -> AccessDecision:  # type: ignore[override]
        return ctx.policy.check(args.path)

    def execute(  # type: ignore[override]
        self, args: ReadFileArgs, decision: AccessDecision, ctx: ToolContext
    ) -> ToolResult:
        target = decision.absolute_path
        if target is None:  # never happens for an allowed decision; fail closed
            return ToolResult.failure("access_denied", "no authorized path")
        rel = decision.relative_path
        max_bytes = ctx.limits.max_file_size_kb * 1024

        # O_NOFOLLOW: refuse if the final component became a symlink after the policy check.
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(target, flags)
        except FileNotFoundError:
            return ToolResult.failure("not_found", f"file not found: {rel}")
        except IsADirectoryError:
            return ToolResult.failure("not_a_file", f"path is a directory: {rel}")
        except OSError as exc:
            return ToolResult.failure("unreadable", f"cannot open {rel}: {type(exc).__name__}")

        # Check the opened descriptor (not the path) so the checks apply to what we read.
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            kind = "a directory" if stat.S_ISDIR(st.st_mode) else "not a regular file"
            return ToolResult.failure("not_a_file", f"{rel} is {kind}")

        with os.fdopen(fd, "rb") as fh:
            if st.st_size > max_bytes:
                return ToolResult.failure(
                    "file_too_large",
                    f"{rel} is {st.st_size} bytes; limit is {max_bytes} bytes. "
                    "Use search_code to locate the relevant section.",
                    size_bytes=st.st_size,
                )
            raw = fh.read(max_bytes + 1)

        if is_probably_binary(target, raw[:8192]):
            return ToolResult.failure(
                "binary_file", f"{rel} appears to be binary", size_bytes=len(raw)
            )

        text = raw.decode("utf-8", errors="replace")
        lines = text.splitlines()
        total = len(lines)
        start = args.start_line
        if total == 0:
            return ToolResult.success(
                {"path": rel, "total_lines": 0, "start_line": 1, "end_line": 0, "content": "",
                 "truncated": False},
                returned_lines=0, size_bytes=len(raw),
            )  # fmt: skip
        if start > total:
            return ToolResult.failure(
                "line_out_of_range", f"start_line {start} exceeds total lines {total} in {rel}"
            )

        requested_end = args.end_line if args.end_line is not None else total
        cap_end = start + ctx.limits.max_read_lines - 1
        end = min(requested_end, total, cap_end)
        truncated_by_cap = end < min(requested_end, total)

        width = len(str(end))
        out_lines: list[str] = []
        long_lines = 0
        for number in range(start, end + 1):
            line = lines[number - 1]
            if len(line) > ctx.limits.max_line_chars:
                line = line[: ctx.limits.max_line_chars] + " …[line truncated]"
                long_lines += 1
            out_lines.append(f"{number:>{width}}| {line}")

        data: dict[str, object] = {
            "path": rel,
            "total_lines": total,
            "start_line": start,
            "end_line": end,
            "truncated": truncated_by_cap,
            "content": "\n".join(out_lines),
        }
        if truncated_by_cap:
            data["next_start_line"] = end + 1
            data["truncation_reason"] = f"max_read_lines={ctx.limits.max_read_lines}"
        if long_lines:
            data["long_lines_truncated"] = long_lines
        return ToolResult.success(
            data,
            returned_lines=end - start + 1,
            size_bytes=len(raw),
            truncated=truncated_by_cap,
        )
