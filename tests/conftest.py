"""Shared fixtures: temporary synthetic repositories (never the real TASCO source)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
import yaml

from harness.config import ToolsConfig, WorkspaceConfig, load_config
from harness.policy import AccessPolicy
from harness.tools import ToolContext, ToolRegistry
from harness.tools.search_code import find_ripgrep

SECRET = "MOCK_SECRET_DO_NOT_LEAK_test"
OUTSIDE = "OUTSIDE_MARKER_do_not_read"

HAS_RG = find_ripgrep() is not None
# HARNESS_REQUIRE_RG=1: ripgrep coverage is mandatory. Tests marked `requires_ripgrep` are then
# never skipped for a missing rg (they fail instead), and the session fails if any of them was
# skipped or none ran. Unrelated skips are not affected.
REQUIRE_RG = os.environ.get("HARNESS_REQUIRE_RG") == "1"
RG_MARKS = [
    pytest.mark.requires_ripgrep,
    pytest.mark.skipif(not HAS_RG and not REQUIRE_RG, reason="ripgrep (rg) not installed"),
]
SEARCH_BACKENDS = ["python", pytest.param("ripgrep", marks=RG_MARKS)]

_RG_NODEIDS: set[str] = set()
_RG_OUTCOMES: dict[str, str] = {}


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    _RG_NODEIDS.update(i.nodeid for i in items if i.get_closest_marker("requires_ripgrep"))


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if report.nodeid not in _RG_NODEIDS:
        return
    if report.skipped:
        _RG_OUTCOMES[report.nodeid] = "skipped"
    elif report.failed:
        _RG_OUTCOMES[report.nodeid] = "failed"
    elif report.when == "call" and report.nodeid not in _RG_OUTCOMES:
        _RG_OUTCOMES[report.nodeid] = "passed"


def _rg_coverage_problem() -> str | None:
    if not REQUIRE_RG:
        return None
    if not _RG_NODEIDS:
        return "no ripgrep-coverage tests were collected"
    not_passed = sorted(n for n in _RG_NODEIDS if _RG_OUTCOMES.get(n) != "passed")
    if not_passed:
        return f"{len(not_passed)} of {len(_RG_NODEIDS)} ripgrep-coverage tests did not pass"
    return None


def pytest_terminal_summary(terminalreporter: Any) -> None:
    passed = sum(v == "passed" for v in _RG_OUTCOMES.values())
    terminalreporter.write_line(
        f"ripgrep coverage: {passed}/{len(_RG_NODEIDS)} passed "
        f"(HARNESS_REQUIRE_RG={'1' if REQUIRE_RG else 'unset'}, rg on PATH: {HAS_RG})"
    )
    problem = _rg_coverage_problem()
    if problem:
        terminalreporter.write_line(f"HARNESS_REQUIRE_RG=1: FAIL - {problem}", red=True)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if _rg_coverage_problem() and session.exitstatus == 0:
        session.exitstatus = 1


def _write(path: Path, text: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding="utf-8")


@pytest.fixture
def workspace(tmp_path: Path) -> dict[str, Path]:
    """parent/
    repo/      <- authorized root
    sibling/   <- must never be reachable
    """
    parent = tmp_path / "parent"
    repo = parent / "repo"
    sibling = parent / "sibling"

    _write(repo / "pubspec.yaml", "name: synthetic\n")
    _write(
        repo / "lib/src/notification/notification_service.dart",
        "\n".join(
            [
                "class NotificationService {",  # 1
                "  Future<void> initialize() async {",  # 2
                "    await requestPermission();",  # 3
                "  }",  # 4
                "}",  # 5
            ]
        )
        + "\n",
    )
    _write(repo / "lib/src/di/injector.dart", "// registers NotificationService\nvoid setup() {}\n")
    _write(repo / "lib/long.dart", "".join(f"// line {i}\n" for i in range(1, 1001)))
    _write(repo / "lib/minified.js", "x" * 5000 + "\n")
    _write(repo / "lib/empty.dart", "")
    _write(repo / "lib/utf8.dart", "// Xin chào — thông báo\n")
    _write(repo / "assets/logo.png", b"\x89PNG\r\n\x1a\n\x00\x00binary")
    _write(repo / "assets/blob.dat", b"abc\x00def")
    _write(repo / "big.txt", "a" * (300 * 1024))
    _write(repo / ".env", f"API_SECRET={SECRET}\n")
    _write(repo / "config/.env.production", f"TOKEN={SECRET}\n")
    _write(repo / "android/key.properties", f"storePassword={SECRET}\n")
    _write(repo / "android/app/upload.jks", f"{SECRET}\n")
    _write(repo / "keys/server.pem", f"-----BEGIN PRIVATE KEY-----\n{SECRET}\n")
    _write(repo / "lib/firebase_options.dart", f"// apiKey: {SECRET}\n")
    _write(repo / ".git/config", f"[remote] {SECRET}\n")
    _write(repo / "build/generated.dart", f"// generated {SECRET}\n")
    _write(repo / ".dart_tool/package_config.json", f"{SECRET}\n")
    _write(repo / "ios/Pods/Thing.swift", f"// {SECRET}\n")

    _write(sibling / "lib/main.dart", f"// {OUTSIDE}\n")
    _write(sibling / "secret.txt", f"{OUTSIDE}\n")

    # Symlinks inside the repo.
    os.symlink(sibling / "lib/main.dart", repo / "lib/outside_link.dart")  # external file
    os.symlink(sibling, repo / "lib/outside_dir")  # external directory
    (repo / "lib/nested/deeper").mkdir(parents=True)
    os.symlink(sibling, repo / "lib/nested/deeper/escape")  # nested external directory
    os.symlink(repo / ".env", repo / "lib/env_link")  # internal link to a sensitive file
    os.symlink(repo / "lib/src", repo / "lib/src_link")  # internal link to allowed dir

    return {"parent": parent, "repo": repo, "sibling": sibling}


@pytest.fixture
def tools_config() -> ToolsConfig:
    return ToolsConfig(
        max_file_size_kb=256,
        max_read_lines=400,
        max_search_results=100,
        timeout_seconds=10,
    )


@pytest.fixture
def policy(workspace: dict[str, Path]) -> AccessPolicy:
    return AccessPolicy(workspace["repo"])


@pytest.fixture
def ctx(policy: AccessPolicy, tools_config: ToolsConfig) -> ToolContext:
    return ToolContext(policy, tools_config)


@pytest.fixture
def registry(ctx: ToolContext) -> ToolRegistry:
    return ToolRegistry.default(ctx, search_backend="python")


def write_config(directory: Path, repo: Path, **overrides: Any) -> Path:
    data: dict[str, Any] = {
        "project": {"name": "TASCO AUTO (test)", "type": "flutter_package"},
        "repository": {"path": str(repo), "access": "read_only", "classification": "synthetic"},
        "agent": {
            "provider": "mock",
            "model": "unused",
            "max_steps": 10,
            "max_tool_calls": 20,
            "max_output_tokens_per_request": 1024,
            "max_total_tokens": 100_000,
            "retry_base_delay_seconds": 0,
        },
        "tools": {
            "max_file_size_kb": 256,
            "max_read_lines": 400,
            "max_search_results": 100,
            "timeout_seconds": 10,
        },
        "tracing": {
            "enabled": True,
            "output_directory": str(directory / "runs"),
            "store_source_content": False,
        },
    }
    for dotted, value in overrides.items():
        node = data
        keys = dotted.split("__")
        for key in keys[:-1]:
            node = node.setdefault(key, {})
        if value is None:
            node.pop(keys[-1], None)
        else:
            node[keys[-1]] = value
    path = directory / "workspace.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


@pytest.fixture
def config(tmp_path: Path, workspace: dict[str, Path]) -> WorkspaceConfig:
    return load_config(write_config(tmp_path, workspace["repo"]))
