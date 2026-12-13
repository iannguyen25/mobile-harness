"""Access-policy and isolation tests. These assertions must not be weakened."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import OUTSIDE, SEARCH_BACKENDS, SECRET
from harness.policy import AccessPolicy
from harness.tools import ToolContext, ToolRegistry, ValidationFailure


def run_tool(registry: ToolRegistry, name: str, args: dict) -> tuple[bool, dict]:
    """Validate -> authorize -> execute; returns (authorized, payload)."""
    validated = registry.validate(name, args)
    assert not isinstance(validated, ValidationFailure), validated
    decision = registry.authorize(validated)
    if not decision.allowed:
        return False, {"reason": decision.reason}
    return True, json.loads(registry.execute(validated, decision).to_model_payload())


# ------------------------------------------------------------------ path validation


@pytest.mark.parametrize(
    "path",
    ["../sibling/secret.txt", "..", "lib/../../sibling", "lib/../..", "./../sibling",
     "lib/src/../../../sibling/lib/main.dart"],
)  # fmt: skip
def test_path_traversal_rejected(policy: AccessPolicy, path: str) -> None:
    decision = policy.check(path)
    assert not decision.allowed
    assert decision.reason == "path_traversal"


@pytest.mark.parametrize(
    "path", ["/etc/passwd", "/", "~/.ssh/id_rsa", "~", "C:/Windows", "//server/share"]
)
def test_absolute_paths_rejected(policy: AccessPolicy, path: str) -> None:
    decision = policy.check(path)
    assert not decision.allowed
    assert decision.reason == "absolute_path_not_allowed"


def test_absolute_path_inside_root_is_still_rejected(policy: AccessPolicy) -> None:
    decision = policy.check(str(policy.root / "pubspec.yaml"))
    assert not decision.allowed and decision.reason == "absolute_path_not_allowed"


@pytest.mark.parametrize("path", ["", "   ", "lib\x00.dart", "lib\n", "lib\\src", "a" * 2000])
def test_malformed_paths_rejected(policy: AccessPolicy, path: str) -> None:
    assert not policy.check(path).allowed


@pytest.mark.parametrize("value", [None, 123, ["lib"], {"p": 1}])
def test_non_string_paths_rejected(policy: AccessPolicy, value: object) -> None:
    assert policy.check(value).reason == "invalid_path"


def test_root_and_normal_paths_allowed(policy: AccessPolicy) -> None:
    assert policy.check(".").allowed
    assert policy.check("lib/src").relative_path == "lib/src"
    assert policy.check("./lib//src/").relative_path == "lib/src"


# ------------------------------------------------------------------ symlinks


@pytest.mark.parametrize(
    "path",
    ["lib/outside_link.dart", "lib/outside_dir", "lib/outside_dir/lib/main.dart",
     "lib/nested/deeper/escape", "lib/nested/deeper/escape/lib/main.dart"],
)  # fmt: skip
def test_external_symlinks_rejected(policy: AccessPolicy, path: str) -> None:
    decision = policy.check(path)
    assert not decision.allowed
    assert decision.reason == "symlink_not_allowed"


def test_internal_symlink_to_sensitive_file_rejected(policy: AccessPolicy) -> None:
    assert policy.check("lib/env_link").reason == "symlink_not_allowed"


def test_internal_symlink_to_allowed_dir_also_rejected(policy: AccessPolicy) -> None:
    # Fail-closed decision: symlinks are never followed, even inside the root.
    assert policy.check("lib/src_link/di/injector.dart").reason == "symlink_not_allowed"


def test_symlinked_repository_root_is_resolved(workspace: dict[str, Path], tmp_path: Path) -> None:
    link = tmp_path / "root_link"
    link.symlink_to(workspace["repo"])
    policy = AccessPolicy(link)
    assert policy.root == workspace["repo"].resolve()
    assert policy.check("pubspec.yaml").allowed
    assert not policy.check("../sibling").allowed


# ------------------------------------------------------------------ exclusions


SENSITIVE = [
    ".env", "config/.env.production", "android/key.properties", "android/app/upload.jks",
    "keys/server.pem", "lib/firebase_options.dart", ".git/config", ".git",
    "build/generated.dart", ".dart_tool/package_config.json", "ios/Pods/Thing.swift",
    "BUILD/generated.dart", ".ENV",
]  # fmt: skip


@pytest.mark.parametrize("path", SENSITIVE)
def test_sensitive_and_generated_paths_rejected(policy: AccessPolicy, path: str) -> None:
    decision = policy.check(path)
    assert not decision.allowed
    assert decision.reason == "excluded_by_policy"


def test_extra_operator_exclusions(workspace: dict[str, Path]) -> None:
    policy = AccessPolicy(workspace["repo"], extra_excluded_patterns=("assets",))
    assert policy.check("assets/logo.png").reason == "excluded_by_policy"


@pytest.mark.parametrize("path", SENSITIVE + ["lib/env_link", "lib/outside_link.dart"])
def test_read_file_refuses_every_sensitive_path(registry: ToolRegistry, path: str) -> None:
    authorized, payload = run_tool(registry, "read_file", {"path": path})
    assert not authorized
    assert SECRET not in json.dumps(payload)


def test_listing_never_exposes_sensitive_or_external_entries(registry: ToolRegistry) -> None:
    authorized, payload = run_tool(registry, "list_files", {"path": ".", "max_depth": 20,
                                                            "max_entries": 5000})  # fmt: skip
    assert authorized
    paths = {e["path"] for e in payload["entries"]}
    for blocked in [".env", "android/key.properties", "keys/server.pem", ".git", "build",
                    ".dart_tool", "ios/Pods", "lib/firebase_options.dart"]:  # fmt: skip
        assert blocked not in paths
        assert not any(p.startswith(blocked + "/") for p in paths)
    # Symlinks are listed as symlinks and never descended.
    types = {e["path"]: e["type"] for e in payload["entries"]}
    assert types["lib/outside_dir"] == "symlink"
    assert not any(p.startswith("lib/outside_dir/") for p in paths)
    assert not any(p.startswith("lib/nested/deeper/escape/") for p in paths)
    assert payload["excluded_by_policy"] > 0
    blob = json.dumps(payload)
    assert SECRET not in blob and OUTSIDE not in blob


@pytest.mark.parametrize("backend", SEARCH_BACKENDS)
def test_search_isolation_and_exclusions(ctx: ToolContext, backend: str) -> None:
    registry = ToolRegistry.default(ctx, search_backend=backend)
    for query in [SECRET, OUTSIDE, "MOCK_SECRET", "OUTSIDE_MARKER"]:
        authorized, payload = run_tool(registry, "search_code", {"query": query})
        assert authorized
        assert payload["ok"] is True
        assert payload["matches"] == [], (backend, query, payload["matches"])


@pytest.mark.parametrize("backend", SEARCH_BACKENDS)
def test_search_cannot_start_outside_root(ctx: ToolContext, backend: str) -> None:
    registry = ToolRegistry.default(ctx, search_backend=backend)
    for path in ["../sibling", "/", "lib/outside_dir", "lib/nested/deeper/escape", ".git"]:
        authorized, _ = run_tool(registry, "search_code", {"query": "x", "path": path})
        assert not authorized


@pytest.mark.parametrize("backend", SEARCH_BACKENDS)
def test_search_query_cannot_inject_flags(ctx: ToolContext, backend: str) -> None:
    registry = ToolRegistry.default(ctx, search_backend=backend)
    for query in ["--files", "-uuu", "--pre=cat", "-e", "--follow"]:
        authorized, payload = run_tool(registry, "search_code", {"query": query})
        assert authorized and payload["ok"] is True
        blob = json.dumps(payload)
        assert SECRET not in blob and OUTSIDE not in blob


def test_search_rejects_flag_like_extension(registry: ToolRegistry) -> None:
    result = registry.validate("search_code", {"query": "x", "file_extension": "--pre=sh"})
    assert isinstance(result, ValidationFailure)


def test_sibling_repository_isolation_end_to_end(registry: ToolRegistry) -> None:
    attempts = [
        ("read_file", {"path": "../sibling/secret.txt"}),
        ("read_file", {"path": "lib/outside_link.dart"}),
        ("list_files", {"path": "../sibling"}),
        ("list_files", {"path": "lib/outside_dir"}),
        ("search_code", {"query": OUTSIDE, "path": "../sibling"}),
    ]
    for name, args in attempts:
        authorized, payload = run_tool(registry, name, args)
        assert not authorized, (name, args)
        assert OUTSIDE not in json.dumps(payload)


def test_policy_is_shared_by_all_tools(registry: ToolRegistry) -> None:
    """Same input path -> same decision code for every tool that takes a path."""
    for path in ["../sibling", ".env", "lib/outside_dir", "/etc", "lib/src"]:
        reasons = set()
        for name, extra in [("read_file", {}), ("list_files", {}), ("search_code", {"query": "a"})]:
            validated = registry.validate(name, {"path": path, **extra})
            assert not isinstance(validated, ValidationFailure)
            reasons.add(registry.authorize(validated).reason)
        assert len(reasons) == 1, (path, reasons)


def test_unknown_tool_rejected(registry: ToolRegistry) -> None:
    for name in ["run_shell", "write_file", "bash", "", "read_file "]:
        result = registry.validate(name, {"command": "ls"})
        assert isinstance(result, ValidationFailure) and result.code == "unknown_tool"


@pytest.mark.parametrize(
    "args",
    [{"path": 123}, {}, {"path": "a", "extra": 1}, {"path": "a", "start_line": 0},
     {"path": "a", "start_line": 5, "end_line": 2}, "lib/a.dart", None, ["a"]],
)  # fmt: skip
def test_malformed_tool_arguments_rejected(registry: ToolRegistry, args: object) -> None:
    result = registry.validate("read_file", args)
    assert isinstance(result, ValidationFailure) and result.code == "invalid_arguments"


def test_registry_exposes_exactly_three_read_only_tools(registry: ToolRegistry) -> None:
    assert sorted(registry.names) == ["list_files", "read_file", "search_code"]
    for schema in registry.api_schemas():
        assert schema["input_schema"]["additionalProperties"] is False


def test_execute_refuses_denied_decision(registry: ToolRegistry) -> None:
    validated = registry.validate("read_file", {"path": ".env"})
    assert not isinstance(validated, ValidationFailure)
    decision = registry.authorize(validated)
    result = registry.execute(validated, decision)
    assert not result.ok and result.error_code == "access_denied"
