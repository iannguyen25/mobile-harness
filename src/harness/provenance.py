"""Build and runtime provenance (V0.1.1), recorded in run_started and summary.json.

Goal: a trace identifies the exact harness build and tool contract that produced it.

- harness_version: the package version string.
- git: commit of the harness checkout and whether the files that define the build
  (src/, prompts/, pyproject.toml, uv.lock) differ from that commit. Best effort: if the
  harness is not running from a git checkout, `available` is false and says why. A dirty
  build is recorded as dirty, never hidden.
- runtime: Python version and platform.
- dependencies: installed versions of the libraries that shape requests and validation.
- tool schemas: canonical JSON (sorted keys, compact separators, UTF-8) and its SHA-256.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path
from typing import Any

from harness import HARNESS_VERSION

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BUILD_PATHS = ("src", "prompts", "pyproject.toml", "uv.lock")
DEPENDENCIES = ("anthropic", "httpx2", "pydantic", "pydantic-core", "pyyaml", "typer", "rich")


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _git(root: Path, timeout: float = 5.0) -> dict[str, Any]:
    git = shutil.which("git")
    if git is None:
        return {"available": False, "reason": "git not found"}
    if not (root / "pyproject.toml").is_file():
        return {"available": False, "reason": "harness is not running from a source checkout"}
    env = {"PATH": os.environ.get("PATH", ""), "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}

    def run(*args: str) -> str | None:
        try:
            done = subprocess.run(  # noqa: S603 - fixed argv
                [git, "-C", str(root), *args],
                capture_output=True,
                text=True,
                timeout=timeout,
                env=env,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        return done.stdout.strip() if done.returncode == 0 else None

    commit = run("rev-parse", "HEAD")
    if commit is None:
        return {"available": False, "reason": "not a git work tree or no commits"}
    status = run("status", "--porcelain=v1", "--untracked-files=normal", "--", *BUILD_PATHS)
    changed = None if status is None else len([ln for ln in status.splitlines() if ln.strip()])
    return {
        "available": True,
        "commit": commit,
        "build_paths": list(BUILD_PATHS),
        "build_dirty": None if changed is None else changed > 0,
        "build_changed_paths_count": changed,
    }


def _versions() -> dict[str, str | None]:
    found: dict[str, str | None] = {}
    for name in DEPENDENCIES:
        try:
            found[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            found[name] = None
    return found


def build_provenance(root: Path = PROJECT_ROOT) -> dict[str, Any]:
    return {
        "harness_version": HARNESS_VERSION,
        "git": _git(root),
        "runtime": {
            "python": platform.python_version(),
            "implementation": sys.implementation.name,
            "platform": platform.platform(),
        },
        "dependencies": _versions(),
    }
