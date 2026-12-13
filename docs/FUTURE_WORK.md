# Future work (documented, not implemented)

These are ideas recorded for later milestones. None of them is part of V0.1.

- **Baseline experiment runner:** N repeated runs per (task, model, prompt version, config hash), aggregated from `summary.json`. This is the recommended next milestone (see HANDOFF_REPORT.md § M).
- **Exact token projection:** optional `messages.count_tokens` before each request, compared against the 4-chars/token estimate.
- **Grounding checker:** deterministically verify that every `path:start-end` citation in the final report was actually returned by a tool during the run.
- **Prompt caching:** a `cache_control` breakpoint on the frozen system prompt and tools, with cache hit rates recorded (fields already in traces).
- **OS-level isolation:** run tools in a separate low-privilege process or container with a read-only bind mount, removing the TOCTOU and privilege limitations.
- **Additional providers** behind the existing `LLMProvider` protocol.
- **Context compaction, memory, RAG, multi-agent, MCP, write tools:** explicitly out of scope until requested.

## Deferred by the Review #001 decision (not implemented in V0.1.1)

- **Non-blocking filesystem access:** open with `O_NONBLOCK` / `lstat` type check before `open`, so FIFOs and other special files cannot block `read_file` (SECURITY.md item 11).
- **Full backend equivalence:** a Python-vs-ripgrep equivalence suite (explicit-path `--max-filesize`, NUL/binary detection, glob semantics, timeout reporting).
- **Python regex worker:** run Python-backend regexes in a killable subprocess with a hard timeout (SECURITY.md item 7).
- **Runtime validation change:** e.g. Pydantic strict mode or schema-first validation. V0.1.1 only declares an offline reference (jsonschema 4.26.0, Draft 2020-12).
- **Prompt and tool-description rewording:** including the `search_code` sentence "excluded files are never searched" (kept unchanged per D3).
- **Proprietary-data protection:** content-level secret scanning of model payloads, data-classification controls beyond `repository.classification`.
