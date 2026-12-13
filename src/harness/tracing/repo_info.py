"""Best-effort repository revision metadata (harness-internal; never exposed to the model).

Runs read-only git commands with a fixed argv. Only the commit hash and a count of changed
paths under the authorized root are recorded — never file names or diffs.
GIT_OPTIONAL_LOCKS=0 prevents `git status` from writing the index lock.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any


def repository_revision(root: Path, timeout: float = 5.0) -> dict[str, Any]:
    git = shutil.which("git")
    if git is None:
        return {"available": False, "reason": "git not found"}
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

    head = run("rev-parse", "HEAD")
    if head is None:
        return {"available": False, "reason": "not a git work tree or no commits"}
    status = run("status", "--porcelain=v1", "--untracked-files=normal", "--", ".")
    changed = None if status is None else len([ln for ln in status.splitlines() if ln.strip()])
    return {
        "available": True,
        "commit": head,
        "working_tree_dirty": None if changed is None else changed > 0,
        "changed_paths_count": changed,
    }
