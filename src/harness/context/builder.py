"""Explicit, human-maintained context. No retrieval, no memory, no indexing.

The system prompt is a versioned Markdown template (prompts/system_vX.Y.md) with a small
front-matter header. Placeholders use `$name` (string.Template) so code braces in the
prompt are never mis-parsed. Missing placeholders raise immediately.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from string import Template

import yaml

from harness.config import WorkspaceConfig

DEFAULT_PROMPT_PATH = Path(__file__).resolve().parents[3] / "prompts" / "system_v0.1.md"


@dataclass(frozen=True)
class BuiltContext:
    system: str
    messages: list[dict[str, object]]
    prompt_id: str
    prompt_version: str
    prompt_template_sha256: str
    rendered_system_sha256: str


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_prompt_template(path: Path) -> tuple[dict[str, str], str]:
    raw = path.read_text(encoding="utf-8")
    if not raw.startswith("---\n"):
        raise ValueError(f"prompt {path} is missing its front-matter header")
    _, header, body = raw.split("---\n", 2)
    meta = yaml.safe_load(header) or {}
    if "version" not in meta or "prompt_id" not in meta:
        raise ValueError(f"prompt {path} front matter needs prompt_id and version")
    return {k: str(v) for k, v in meta.items()}, body.strip() + "\n"


def build_context(
    config: WorkspaceConfig, task: str, prompt_path: Path = DEFAULT_PROMPT_PATH
) -> BuiltContext:
    task = task.strip()
    if not task:
        raise ValueError("task must not be empty")
    meta, template_text = load_prompt_template(prompt_path)
    system = Template(template_text).substitute(
        project_name=config.project.name,
        project_type=config.project.type,
        max_steps=config.agent.max_steps,
        max_tool_calls=config.agent.max_tool_calls,
        max_read_lines=config.tools.max_read_lines,
        max_search_results=config.tools.max_search_results,
    )
    user_message = (
        "Investigation task (from the operator):\n"
        f"<task>\n{task}\n</task>\n\n"
        "Investigate using the tools, then reply with the final report in the required format."
    )
    return BuiltContext(
        system=system,
        messages=[{"role": "user", "content": user_message}],
        prompt_id=meta["prompt_id"],
        prompt_version=meta["version"],
        prompt_template_sha256=_sha256(prompt_path.read_text(encoding="utf-8")),
        rendered_system_sha256=_sha256(system),
    )
