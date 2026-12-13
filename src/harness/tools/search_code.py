"""search_code: bounded code search inside the authorized repository.

Backends:
  - ripgrep (preferred, when an `rg` executable is on PATH)
  - pure Python (fallback) using the same policy walker as list_files

Both backends apply the same exclusion policy, and *every* reported match path is re-checked
with AccessPolicy.check() before it is returned (defense in depth), so search can never
surface a path that read_file would refuse.

ripgrep is invoked with a fixed argument vector built here. The model controls only:
  - the query string (passed after `-e`, so it can never be parsed as a flag)
  - the start path (validated by the policy, passed after `--`)
  - an optional file extension (validated against ^[A-Za-z0-9]{1,10}$)
  - booleans (regex / case_sensitive) that select fixed flags
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from typing import ClassVar, Literal

from pydantic import Field

from harness.policy import AccessDecision
from harness.policy.exclusions import all_patterns
from harness.tools.base import (
    ToolArgs,
    ToolContext,
    ToolResult,
    WalkStats,
    is_probably_binary,
    walk,
)

MAX_RG_OUTPUT_BYTES = 8 * 1024 * 1024


class SearchCodeArgs(ToolArgs):
    query: str = Field(min_length=1, max_length=300, description="Text or regex to search for.")
    regex: bool = Field(default=False, description="Treat query as a regular expression.")
    path: str = Field(default=".", description="Repository-relative directory or file to search.")
    file_extension: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z0-9]{1,10}$",
        description="Only search files with this extension, e.g. 'dart' or 'yaml'.",
    )
    case_sensitive: bool = Field(default=False)
    max_results: int = Field(default=50, ge=1, le=1000, description="Maximum matches returned.")


def find_ripgrep() -> str | None:
    found = shutil.which("rg")
    return found if found and os.access(found, os.X_OK) else None


class SearchCodeTool:
    name: ClassVar[str] = "search_code"
    description: ClassVar[str] = (
        "Search the authorized repository for text or a regex (class names, methods, imports, "
        "config keys). Returns repository-relative paths, 1-based line numbers and the matched "
        "line. Excluded and sensitive files are never searched. Results are bounded."
    )
    args_model: ClassVar[type[ToolArgs]] = SearchCodeArgs

    def __init__(self, backend: Literal["auto", "ripgrep", "python"] = "auto") -> None:
        self._rg = find_ripgrep() if backend in ("auto", "ripgrep") else None
        if backend == "ripgrep" and self._rg is None:
            raise RuntimeError("ripgrep backend requested but `rg` was not found on PATH")
        self.backend = "ripgrep" if self._rg else "python"
        self.backend_version = _rg_version(self._rg) if self._rg else None

    def authorize(self, args: SearchCodeArgs, ctx: ToolContext) -> AccessDecision:  # type: ignore[override]
        return ctx.policy.check(args.path)

    def execute(  # type: ignore[override]
        self, args: SearchCodeArgs, decision: AccessDecision, ctx: ToolContext
    ) -> ToolResult:
        target = decision.absolute_path
        if target is None:  # never happens for an allowed decision; fail closed
            return ToolResult.failure("access_denied", "no authorized path")
        if not target.exists():
            return ToolResult.failure("not_found", f"path not found: {decision.relative_path}")
        if args.regex:
            try:
                re.compile(args.query)
            except re.error as exc:
                return ToolResult.failure("invalid_query", f"invalid regex: {exc}")

        limit = min(args.max_results, ctx.limits.max_search_results)
        if self._rg:
            outcome = self._search_rg(args, decision, ctx, limit)
        else:
            outcome = self._search_python(args, decision, ctx, limit)
        if isinstance(outcome, ToolResult):
            return outcome
        matches, truncated, timed_out, dropped, non_utf8 = outcome

        data: dict[str, object] = {
            "query": args.query,
            "path": decision.relative_path,
            "matches": matches,
            "returned": len(matches),
            "truncated": truncated,
            "backend": self.backend,
        }
        if timed_out:
            data["timed_out"] = True
            data["note"] = f"search stopped after {ctx.limits.timeout_seconds}s; results partial"
        if limit < args.max_results:
            data["max_results_capped_to"] = limit
        return ToolResult.success(
            data,
            returned=len(matches),
            truncated=truncated,
            timed_out=timed_out,
            backend=self.backend,
            dropped_by_policy_recheck=dropped,
            dropped_non_utf8=non_utf8,
        )

    # ------------------------------------------------------------------ ripgrep

    def _rg_argv(
        self, args: SearchCodeArgs, decision: AccessDecision, ctx: ToolContext
    ) -> list[str]:
        assert self._rg is not None and decision.absolute_path is not None  # noqa: S101
        argv = [
            self._rg,
            "--json",
            "--no-config",
            "--no-ignore",  # exclusions come from our explicit policy, not .gitignore
            "--hidden",
            "--sort=path",  # deterministic order
            f"--max-filesize={ctx.limits.max_file_size_kb}K",
            f"--max-columns={ctx.limits.max_line_chars}",
            "--max-columns-preview",
            "--case-sensitive" if args.case_sensitive else "--ignore-case",
        ]
        if not args.regex:
            argv.append("--fixed-strings")
        if args.file_extension:
            argv.append(f"--glob=*.{args.file_extension}")
        # Negative globs come last so they take precedence over the positive glob.
        for pattern in all_patterns(ctx.policy.extra):
            argv.append(f"--iglob=!{pattern}")
        argv += ["-e", args.query, "--", str(decision.absolute_path)]
        return argv

    def _search_rg(
        self, args: SearchCodeArgs, decision: AccessDecision, ctx: ToolContext, limit: int
    ) -> ToolResult | tuple[list[dict[str, object]], bool, bool, int, int]:
        argv = self._rg_argv(args, decision, ctx)
        env = {"PATH": os.environ.get("PATH", ""), "LC_ALL": "C"}
        proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            env=env,
            cwd=str(ctx.policy.root),
        )
        timed_out = threading.Event()

        def _kill() -> None:
            timed_out.set()
            proc.kill()

        timer = threading.Timer(ctx.limits.timeout_seconds, _kill)
        timer.start()
        matches: list[dict[str, object]] = []
        truncated = False
        dropped = 0  # match path refused by the policy re-check (or outside the root)
        non_utf8 = 0  # rg reported the path or line as non-UTF-8 bytes; not a policy decision
        read_bytes = 0
        try:
            assert proc.stdout is not None  # noqa: S101 - PIPE requested
            for raw_line in proc.stdout:
                read_bytes += len(raw_line)
                if read_bytes > MAX_RG_OUTPUT_BYTES:
                    truncated = True
                    break
                try:
                    event = json.loads(raw_line)
                except json.JSONDecodeError:
                    continue
                if event.get("type") != "match":
                    continue
                if len(matches) >= limit:
                    truncated = True
                    break
                data = event.get("data", {})
                abs_path = data.get("path", {}).get("text")
                line_text = data.get("lines", {}).get("text")
                if abs_path is None or line_text is None:  # non-UTF-8 path or content
                    non_utf8 += 1
                    continue
                rel = _relativize(abs_path, ctx)
                if rel is None or not ctx.policy.check(rel).allowed:
                    dropped += 1
                    continue
                matches.append(
                    {"path": rel, "line": data.get("line_number"), "text": _clip(line_text, ctx)}
                )
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()
            _, stderr = proc.communicate()

        if proc.returncode == 2 and not matches and not timed_out.is_set() and not truncated:
            message = stderr.decode("utf-8", errors="replace").strip().splitlines()
            return ToolResult.failure(
                "search_failed", (message[-1] if message else "ripgrep error")[:300]
            )
        return matches, truncated, timed_out.is_set(), dropped, non_utf8

    # ------------------------------------------------------------------ python

    def _search_python(
        self, args: SearchCodeArgs, decision: AccessDecision, ctx: ToolContext, limit: int
    ) -> tuple[list[dict[str, object]], bool, bool, int, int]:
        # Non-UTF-8 files are skipped as binary by is_probably_binary, so non_utf8 is always 0.
        flags = 0 if args.case_sensitive else re.IGNORECASE
        pattern = re.compile(args.query if args.regex else re.escape(args.query), flags)
        deadline = time.monotonic() + ctx.limits.timeout_seconds
        max_bytes = ctx.limits.max_file_size_kb * 1024
        target = decision.absolute_path
        if target is None:  # never happens for an allowed decision; fail closed
            return ToolResult.failure("access_denied", "no authorized path")

        if target.is_file():
            files = [decision.relative_path]
        else:
            stats = WalkStats()
            files = [
                e.rel_path
                for e in walk(ctx.policy, target, max_depth=10_000, stats=stats)
                if e.kind == "file" and (e.size or 0) <= max_bytes
            ]
        if args.file_extension:
            suffix = "." + args.file_extension.lower()
            files = [f for f in files if f.lower().endswith(suffix)]

        matches: list[dict[str, object]] = []
        dropped = 0
        for rel in files:
            if time.monotonic() > deadline:
                return matches, True, True, dropped, 0
            check = ctx.policy.check(rel)
            if not check.allowed or check.absolute_path is None:
                dropped += 1
                continue
            try:
                with open(check.absolute_path, "rb") as fh:
                    raw = fh.read(max_bytes + 1)
            except OSError:
                continue
            if len(raw) > max_bytes or is_probably_binary(check.absolute_path, raw[:8192]):
                continue
            for number, line in enumerate(raw.decode("utf-8", errors="replace").splitlines(), 1):
                if pattern.search(line):
                    if len(matches) >= limit:
                        return matches, True, False, dropped, 0
                    matches.append({"path": rel, "line": number, "text": _clip(line, ctx)})
        return matches, False, False, dropped, 0


def _rg_version(rg: str) -> str:
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv
            [rg, "--version"], capture_output=True, text=True, timeout=5, check=False,
            env={"PATH": os.environ.get("PATH", ""), "LC_ALL": "C"},
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"unavailable ({type(exc).__name__})"
    first = done.stdout.strip().splitlines()
    return first[0] if done.returncode == 0 and first else f"unavailable (exit {done.returncode})"


def _relativize(abs_path: str, ctx: ToolContext) -> str | None:
    from pathlib import Path

    candidate = Path(abs_path)
    try:
        rel = candidate.relative_to(ctx.policy.root).as_posix()
    except ValueError:
        return None
    return rel or "."


def _clip(text: str, ctx: ToolContext) -> str:
    text = text.rstrip("\r\n")
    limit = ctx.limits.max_line_chars
    return text if len(text) <= limit else text[:limit] + " …[line truncated]"
