"""Deterministic, fail-closed access validation.

All filesystem tools call `AccessPolicy.check()` before touching the filesystem. A path is
allowed only if *every* rule passes; any unexpected condition denies.

Rules (in order):
  1. input is a string, non-empty after strip, no NUL / control characters, bounded length
  2. not absolute, not home-relative (~), no Windows drive or UNC prefix
  3. no '..' component (rejected lexically, before any resolution)
  4. no component matches the exclusion policy (exclusions.py)
  5. every existing component under the root is not a symbolic link (symlinks are never
     followed, whether their target is inside or outside the root)
  6. the realpath of the result is the root or lies under the root

Limitations (documented in docs/SECURITY.md): this is an application-level check, not an OS
sandbox. A path can change between check and use (TOCTOU); read_file narrows this with
O_NOFOLLOW on the final component only.
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from harness.policy.exclusions import excluded_component

MAX_PATH_CHARS = 1024


@dataclass(frozen=True)
class AccessDecision:
    allowed: bool
    reason: str  # machine-readable code, e.g. "allowed", "path_traversal"
    detail: str = ""
    relative_path: str = ""  # normalized, repository-relative (POSIX) when allowed
    absolute_path: Path | None = None

    def to_trace(self) -> dict[str, str | bool]:
        return {"allowed": self.allowed, "reason": self.reason, "detail": self.detail}


def _deny(reason: str, detail: str = "") -> AccessDecision:
    return AccessDecision(allowed=False, reason=reason, detail=detail)


class AccessPolicy:
    def __init__(self, root: Path, extra_excluded_patterns: tuple[str, ...] = ()) -> None:
        resolved = Path(os.path.realpath(root))
        if not resolved.is_dir():
            raise ValueError(f"policy root is not a directory: {resolved}")
        self.root = resolved
        self.extra = tuple(extra_excluded_patterns)

    # ------------------------------------------------------------------ public API

    def check(self, raw_path: object) -> AccessDecision:
        """Validate a model-supplied, repository-relative path. Never raises."""
        try:
            return self._check(raw_path)
        except Exception as exc:  # fail closed on anything unexpected
            return _deny("policy_internal_error", type(exc).__name__)

    def is_excluded_name(self, name: str) -> str | None:
        return excluded_component(name, self.extra)

    def is_within_root(self, candidate: Path) -> bool:
        real = Path(os.path.realpath(candidate))
        return real == self.root or self.root in real.parents

    def relative(self, absolute: Path) -> str:
        rel = absolute.relative_to(self.root).as_posix()
        return rel or "."

    # ------------------------------------------------------------------ rules

    def _check(self, raw_path: object) -> AccessDecision:
        if not isinstance(raw_path, str):
            return _deny("invalid_path", "path must be a string")
        # No stripping: the path is validated exactly as the model sent it.
        path = raw_path
        if path.strip() == "":
            return _deny("invalid_path", "path is empty")
        if len(path) > MAX_PATH_CHARS:
            return _deny("invalid_path", "path too long")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in path):
            return _deny("invalid_path", "path contains control characters")
        if "\\" in path:
            return _deny("invalid_path", "backslashes are not allowed; use '/'")

        if path.startswith(("/", "~")) or (len(path) >= 2 and path[1] == ":"):
            return _deny("absolute_path_not_allowed", "paths must be repository-relative")

        parts = [p for p in PurePosixPath(path).parts if p not in ("", ".")]
        if any(p == ".." for p in parts):
            return _deny("path_traversal", "'..' components are not allowed")

        for part in parts:
            pattern = excluded_component(part, self.extra)
            if pattern is not None:
                return _deny("excluded_by_policy", f"component matches exclusion '{pattern}'")

        # Walk component by component; refuse any symlink (lstat does not follow).
        current = self.root
        for part in parts:
            current = current / part
            try:
                st = os.lstat(current)
            except FileNotFoundError:
                # Non-existent paths are allowed through the policy; the tool reports not_found.
                # Remaining components cannot be symlinks because they do not exist.
                break
            except OSError as exc:
                return _deny("path_inaccessible", type(exc).__name__)
            if stat.S_ISLNK(st.st_mode):
                return _deny("symlink_not_allowed", "symbolic links are not followed")

        candidate = self.root.joinpath(*parts) if parts else self.root
        if not self.is_within_root(candidate):
            return _deny("outside_repository_root")

        rel = "/".join(parts) if parts else "."
        return AccessDecision(
            allowed=True, reason="allowed", relative_path=rel, absolute_path=candidate
        )
