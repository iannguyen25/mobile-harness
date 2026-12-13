from __future__ import annotations

from pathlib import Path

import pytest

from conftest import write_config
from harness.config import ConfigError, load_config


def test_valid_config(tmp_path: Path, workspace: dict[str, Path]) -> None:
    cfg = load_config(write_config(tmp_path, workspace["repo"]))
    assert cfg.repository.path == workspace["repo"].resolve()
    assert cfg.agent.model == "mock-scripted"  # mock provider ignores model
    assert len(cfg.fingerprint()) == 64


def test_fingerprint_is_stable_and_sensitive(tmp_path: Path, workspace: dict[str, Path]) -> None:
    a = load_config(write_config(tmp_path, workspace["repo"])).fingerprint()
    b = load_config(write_config(tmp_path, workspace["repo"])).fingerprint()
    c = load_config(write_config(tmp_path, workspace["repo"], agent__max_steps=11)).fingerprint()
    assert a == b != c


def test_env_expansion(tmp_path: Path, workspace: dict[str, Path], monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-test-model")
    path = write_config(tmp_path, workspace["repo"], agent__provider="anthropic",
                        agent__model="${ANTHROPIC_MODEL}")  # fmt: skip
    assert load_config(path).agent.model == "claude-test-model"


def test_missing_env_variable(tmp_path: Path, workspace: dict[str, Path], monkeypatch) -> None:
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    path = write_config(tmp_path, workspace["repo"], agent__provider="anthropic",
                        agent__model="${ANTHROPIC_MODEL}")  # fmt: skip
    with pytest.raises(ConfigError, match="ANTHROPIC_MODEL"):
        load_config(path)


def test_invalid_repository_root_missing(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="does not exist"):
        load_config(write_config(tmp_path, tmp_path / "nope"))


def test_invalid_repository_root_is_file(tmp_path: Path) -> None:
    f = tmp_path / "file.txt"
    f.write_text("x")
    with pytest.raises(ConfigError, match="not a directory"):
        load_config(write_config(tmp_path, f))


def test_repository_root_cannot_be_filesystem_root(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="filesystem root"):
        load_config(write_config(tmp_path, Path("/")))


def test_relative_repository_path_resolves_against_config_dir(
    tmp_path: Path, workspace: dict[str, Path]
) -> None:
    rel = workspace["repo"].relative_to(tmp_path)
    cfg = load_config(write_config(tmp_path, rel))
    assert cfg.repository.path == workspace["repo"].resolve()


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("agent__max_steps", 0),
        ("agent__max_steps", 10_000),
        ("agent__max_tool_calls", -1),
        ("agent__max_output_tokens_per_request", 10),
        ("agent__max_total_tokens", 500),
        ("tools__max_read_lines", 0),
        ("tools__timeout_seconds", 0),
        ("tools__max_search_results", 0),
    ],
)
def test_invalid_execution_limits(tmp_path: Path, workspace: dict[str, Path], key, value) -> None:
    with pytest.raises(ConfigError, match="invalid configuration"):
        load_config(write_config(tmp_path, workspace["repo"], **{key: value}))


def test_output_tokens_cannot_exceed_total(tmp_path: Path, workspace: dict[str, Path]) -> None:
    path = write_config(tmp_path, workspace["repo"], agent__max_output_tokens_per_request=8000,
                        agent__max_total_tokens=5000)  # fmt: skip
    with pytest.raises(ConfigError, match="max_output_tokens_per_request"):
        load_config(path)


@pytest.mark.parametrize(
    "missing",
    ["project", "repository", "agent", "tools", "repository__classification", "agent__max_steps",
     "repository__access"],
)  # fmt: skip
def test_missing_required_configuration(
    tmp_path: Path, workspace: dict[str, Path], missing
) -> None:
    with pytest.raises(ConfigError):
        load_config(write_config(tmp_path, workspace["repo"], **{missing: None}))


def test_write_access_is_rejected(tmp_path: Path, workspace: dict[str, Path]) -> None:
    with pytest.raises(ConfigError):
        load_config(write_config(tmp_path, workspace["repo"], repository__access="read_write"))


def test_unknown_keys_rejected(tmp_path: Path, workspace: dict[str, Path]) -> None:
    with pytest.raises(ConfigError, match="Extra inputs"):
        load_config(write_config(tmp_path, workspace["repo"], agent__shell_enabled=True))


def test_invalid_exclusion_pattern(tmp_path: Path, workspace: dict[str, Path]) -> None:
    with pytest.raises(ConfigError):
        load_config(write_config(tmp_path, workspace["repo"],
                                 tools__extra_excluded_patterns=["a/b"]))  # fmt: skip


def test_config_file_not_found(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "missing.yaml")


def test_config_not_yaml_mapping(tmp_path: Path) -> None:
    p = tmp_path / "bad.yaml"
    p.write_text("- just\n- a list\n")
    with pytest.raises(ConfigError, match="mapping"):
        load_config(p)


def test_example_configs_parse_as_yaml() -> None:
    import yaml

    root = Path(__file__).resolve().parents[1] / "configs"
    for name in ("workspace.example.yaml", "synthetic.yaml"):
        data = yaml.safe_load((root / name).read_text())
        assert data["repository"]["access"] == "read_only"
        assert "sk-ant" not in (root / name).read_text()
