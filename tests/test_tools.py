from __future__ import annotations

import json

import pytest

from conftest import SEARCH_BACKENDS
from harness.config import ToolsConfig
from harness.tools import ToolContext, ToolRegistry
from test_security import run_tool


def test_authorized_read(registry: ToolRegistry) -> None:
    ok, payload = run_tool(registry, "read_file",
                           {"path": "lib/src/notification/notification_service.dart"})  # fmt: skip
    assert ok and payload["ok"]
    assert payload["total_lines"] == 5
    assert payload["content"].splitlines()[1] == "2|   Future<void> initialize() async {"
    assert payload["truncated"] is False


def test_accurate_line_ranges(registry: ToolRegistry) -> None:
    _, payload = run_tool(registry, "read_file", {"path": "lib/long.dart", "start_line": 500,
                                                  "end_line": 502})  # fmt: skip
    lines = payload["content"].splitlines()
    assert lines == ["500| // line 500", "501| // line 501", "502| // line 502"]
    assert (payload["start_line"], payload["end_line"]) == (500, 502)


def test_read_truncation_metadata(registry: ToolRegistry) -> None:
    _, payload = run_tool(registry, "read_file", {"path": "lib/long.dart"})
    assert payload["truncated"] is True
    assert payload["end_line"] == 400
    assert payload["next_start_line"] == 401
    assert payload["total_lines"] == 1000
    _, tail = run_tool(registry, "read_file", {"path": "lib/long.dart", "start_line": 901})
    assert tail["truncated"] is False and tail["end_line"] == 1000


def test_end_line_beyond_file_is_clamped(registry: ToolRegistry) -> None:
    _, payload = run_tool(registry, "read_file",
                          {"path": "lib/src/di/injector.dart", "end_line": 99})  # fmt: skip
    assert payload["end_line"] == 2 and payload["truncated"] is False


def test_start_line_out_of_range(registry: ToolRegistry) -> None:
    _, payload = run_tool(registry, "read_file", {"path": "lib/src/di/injector.dart",
                                                  "start_line": 50})  # fmt: skip
    assert payload["ok"] is False and payload["error"]["code"] == "line_out_of_range"


def test_long_lines_are_clipped(registry: ToolRegistry) -> None:
    _, payload = run_tool(registry, "read_file", {"path": "lib/minified.js"})
    assert payload["long_lines_truncated"] == 1
    assert len(payload["content"]) < 2_100


def test_empty_and_utf8_files(registry: ToolRegistry) -> None:
    _, empty = run_tool(registry, "read_file", {"path": "lib/empty.dart"})
    assert empty["ok"] and empty["total_lines"] == 0
    _, utf8 = run_tool(registry, "read_file", {"path": "lib/utf8.dart"})
    assert "Xin chào" in utf8["content"]


@pytest.mark.parametrize("path", ["assets/logo.png", "assets/blob.dat"])
def test_binary_file_rejected(registry: ToolRegistry, path: str) -> None:
    _, payload = run_tool(registry, "read_file", {"path": path})
    assert payload["ok"] is False and payload["error"]["code"] == "binary_file"
    assert "PNG" not in json.dumps(payload)


def test_oversized_file_rejected(registry: ToolRegistry) -> None:
    _, payload = run_tool(registry, "read_file", {"path": "big.txt"})
    assert payload["ok"] is False and payload["error"]["code"] == "file_too_large"


def test_read_missing_and_directory(registry: ToolRegistry) -> None:
    _, missing = run_tool(registry, "read_file", {"path": "lib/nope.dart"})
    assert missing["error"]["code"] == "not_found"
    _, directory = run_tool(registry, "read_file", {"path": "lib"})
    assert directory["error"]["code"] == "not_a_file"


def test_directory_listing_limits(registry: ToolRegistry) -> None:
    _, shallow = run_tool(registry, "list_files", {"path": ".", "max_depth": 1})
    assert all("/" not in e["path"] for e in shallow["entries"])
    _, limited = run_tool(registry, "list_files", {"path": ".", "max_depth": 5, "max_entries": 3})
    assert limited["returned"] == 3 and limited["truncated"] is True


def test_listing_capped_by_config(policy) -> None:
    limits = ToolsConfig(max_file_size_kb=256, max_read_lines=400, max_search_results=100,
                         timeout_seconds=10, max_list_entries=2, max_list_depth=1)  # fmt: skip
    registry = ToolRegistry.default(ToolContext(policy, limits), "python")
    _, payload = run_tool(registry, "list_files", {"path": ".", "max_depth": 9, "max_entries": 99})
    assert payload["returned"] == 2 and payload["effective_max_depth"] == 1
    assert "capped" in payload["note"]


def test_listing_is_deterministic(registry: ToolRegistry) -> None:
    _, a = run_tool(registry, "list_files", {"path": ".", "max_depth": 5})
    _, b = run_tool(registry, "list_files", {"path": ".", "max_depth": 5})
    assert a == b


def test_list_not_found(registry: ToolRegistry) -> None:
    _, payload = run_tool(registry, "list_files", {"path": "missing_dir"})
    assert payload["error"]["code"] == "not_found"


@pytest.mark.parametrize("backend", SEARCH_BACKENDS)
def test_code_search(ctx: ToolContext, backend: str) -> None:
    registry = ToolRegistry.default(ctx, search_backend=backend)
    _, payload = run_tool(registry, "search_code", {"query": "NotificationService"})
    found = {(m["path"], m["line"]) for m in payload["matches"]}
    assert ("lib/src/notification/notification_service.dart", 1) in found
    assert ("lib/src/di/injector.dart", 1) in found
    assert payload["backend"] == backend


@pytest.mark.parametrize("backend", SEARCH_BACKENDS)
def test_search_regex_extension_case_and_limit(ctx: ToolContext, backend: str) -> None:
    registry = ToolRegistry.default(ctx, search_backend=backend)
    _, regex = run_tool(registry, "search_code", {"query": r"Future<void>\s+initialize",
                                                  "regex": True})  # fmt: skip
    assert [m["line"] for m in regex["matches"]] == [2]
    _, ext = run_tool(registry, "search_code", {"query": "name", "file_extension": "yaml"})
    assert {m["path"] for m in ext["matches"]} == {"pubspec.yaml"}
    _, cs = run_tool(registry, "search_code", {"query": "notificationservice",
                                               "case_sensitive": True})  # fmt: skip
    assert cs["matches"] == []
    _, limited = run_tool(registry, "search_code", {"query": "line", "max_results": 5})
    assert limited["returned"] == 5 and limited["truncated"] is True


@pytest.mark.parametrize("backend", SEARCH_BACKENDS)
def test_search_scoped_path(ctx: ToolContext, backend: str) -> None:
    registry = ToolRegistry.default(ctx, search_backend=backend)
    _, payload = run_tool(registry, "search_code", {"query": "NotificationService",
                                                    "path": "lib/src/di"})  # fmt: skip
    assert {m["path"] for m in payload["matches"]} == {"lib/src/di/injector.dart"}


def test_search_invalid_regex(registry: ToolRegistry) -> None:
    _, payload = run_tool(registry, "search_code", {"query": "(unclosed", "regex": True})
    assert payload["error"]["code"] == "invalid_query"


def test_search_skips_binary_and_oversized(registry: ToolRegistry) -> None:
    _, payload = run_tool(registry, "search_code", {"query": "PNG"})
    assert payload["matches"] == []
    _, big = run_tool(registry, "search_code", {"query": "aaaa", "path": "big.txt"})
    assert big["matches"] == []
