# Future work (documented, not implemented)

These are ideas recorded for later milestones. None of them is part of V0.1.

- **Baseline experiment runner:** N repeated runs per (task, model, prompt version, config hash), aggregated from `summary.json`. This is the recommended next milestone (see HANDOFF_REPORT.md § M).
- **Exact token projection:** optional `messages.count_tokens` before each request, compared against the 4-chars/token estimate.
- **Grounding checker:** deterministically verify that every `path:start-end` citation in the final report was actually returned by a tool during the run.
- **Prompt caching:** a `cache_control` breakpoint on the frozen system prompt and tools, with cache hit rates recorded (fields already in traces).
- **OS-level isolation:** run tools in a separate low-privilege process or container with a read-only bind mount, removing the TOCTOU and privilege limitations.
- **Additional providers** behind the existing `LLMProvider` protocol.
- **Context compaction, memory, RAG, multi-agent, MCP, write tools:** explicitly out of scope until requested.
