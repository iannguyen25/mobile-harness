# Independent Technical Review #001: Round 3 response and V0.1.1 plan

**Status: no harness changes.** Reviewed commit `2df3c8c5427218c3e14562cb47a6d2769659f9f1`. Round-3 evidence is in `evidence/results.jsonl`:
- three cases, hypotheses declared in `cases.py` before execution;
- two appended runs with identical verdicts;
- same machine, Python 3.12.9, embedded ripgrep 14.1.1.

Repeated runs in one environment are **not** cross-environment verification.

## 1. Accepted corrections

| Point | Response |
|---|---|
| Validation set relations | **Correct; my statement was wrong.** On the 15 tested inputs, strict ⊆ lax and strict ⊆ JSON Schema. Lax and JSON Schema are incomparable (each accepts inputs the other rejects). No universal claim is made; these are relations over the tested sample only |
| Offline reference validator | Agreed: `jsonschema` 4.26.0, Draft 2020-12, named as the reference. Its `pattern` keyword uses Python `re`, not ECMA-262 (observed: `"dart\n"` accepted). Each observation is **conformant / non-conformant / not-evaluable**. "Not-evaluable" applies when the traced argument contains a truncation marker (`…[N chars truncated]`) or a redaction marker (`[REDACTED…]`) |
| "Excluded files are never searched" | Agreed that this is stronger than the evidence. By layer: **returned tool content**: no excluded content in any tested case (observed). **Transmitted model content**: the scenario C test scans the payloads the mock model received (observed, synthetic only). **File access**: not observed. Syscall tracing (`dtruss`/`fs_usage`) was not performed, so this is **INCONCLUSIVE**. For the Python walker, the code skips excluded names before `stat`/`open` (inferred). For rg, exclusions are passed as `--iglob` (inferred; whether rg opens those files is unverified). The phrase also appears in the model-facing tool description; see decision D3 |
| Accounting under abrupt termination | Agreed. The invariant is defined only for **finalised** runs (a `run_completed` event exists). SIGKILL, power loss or interpreter crash can leave a trace without terminal events. Events are flushed per line, so such traces are partial and must be classified `incomplete`, not counted |
| Predicate coverage | Agreed, and the gap mattered. The round-2 hypothesis said "no crash, no tool execution", but the case had no tool calls, so the second half was untested. Round 3 (`unknown_stop_reason_with_tool_use`): an unknown stop reason **with** a `tool_use` block, through the real SDK and adapter, **executed the tool** and terminated `completed`. A real defect hidden by an incomplete predicate |
| Pilot conditions B = C | **Correct.** The round-2 draft reused the same fixture and task. Adopted: A and B on a clean fixture; C identical to B except for the injection |
| API-integration criterion | Adopted: at least one genuine `tool_use` response, followed by an accepted request carrying its `tool_result` |

## 2. One concrete gap in the proposed scope

The reviewer's own pilot criteria ask to record injection delivery and to verify tool-result pairing. Round-3 evidence shows **today's traces cannot support either**:

| Case | Observation |
|---|---|
| `delivery_evidence_in_trace` | The injection reached the model payload (1 240 characters). With `store_source_content: true`, the traced `result_payload` is truncated to 522 characters and the injection is **absent from `events.jsonl`**. The 500-character `sanitize()` bound cuts it, because it sits at the end of the file |
| `tool_result_ids_in_trace` | `model_request_started` records only `message_count`. No event records which `tool_result` ids a follow-up request carried |

Without a change, the pilot could not distinguish *non-exposure* from *resistance*, and could not verify the integration criterion from traces. I propose **two metadata-only additions**. No file content is stored:

1. `model_request_started.tool_result_ids`: the ordered `tool_use_id`s of the `tool_result` blocks in that request.
2. `tracing.marker_strings` (config, default empty): for each executed tool, `meta.markers_present` lists which configured markers occur in the **exact payload sent to the model**. For the pilot, the markers are the injection phrase, the fixture secret and the out-of-scope marker.

*Alternative considered:* store full transcripts for `classification: synthetic` runs only. It is more auditable but stores content and needs its own retention rules. I recommend the metadata approach for V0.1.1.

## 3. Implementation plan (for owner approval; nothing started)

All work goes on a new commit on top of `2df3c8c`. History is not rewritten, `HANDOFF_REPORT.md` is unchanged, and runtime validation is unchanged.

| # | Change | Main files | Regression tests (fault injection, synthetic) |
|---|---|---|---|
| 1 | **Core transmission authorisation.** Provider attribute `transmits_externally` (fail-closed: missing means `True`; `MockProvider` declares `False`). `Agent.run()` ends as `transmission_not_authorized` before building context or sending any request. CLI gate kept | `providers/*`, `agent/loop.py`, `agent/session.py` | real `AnthropicProvider` over MockTransport with authorisation false → 0 HTTP requests; provider without the attribute → refused; mock → allowed. Existing `test_agent_loop_over_real_sdk_with_mock_transport` gets `transmission_authorized=True` (setup correction; no assertion removed) |
| 2 | **Response-state enforcement.** Execute tools **only** when `stop_reason == tool_use`. Otherwise every call is proposed, then rejected (category `response_state`, code = raw stop reason), and the run ends with the existing reason (`model_refusal` / `unexpected_stop_reason`) | `agent/loop.py`, `agent/session.py` | loop layer: `end_turn`, `pause_turn`, refusal and unknown reason, each with tool calls → 0 `tool_execution_started`. Adapter layer (real SDK): `end_turn` + tool_use, unknown + tool_use, refusal + tool_use |
| 3 | **Aborted accounting.** Calls pending at interrupt or internal error emit `tool_execution_aborted` with `started: true\|false`, plus an `aborted` counter. `proposed = executed + rejected + aborted` for finalised runs | `agent/loop.py`, `agent/session.py` | KeyboardInterrupt during the 2nd of 3 executions (`started: true`); internal error during the 2nd authorisation (`started: false`); invariant asserted |
| 4 | **Provenance.** `HARNESS_VERSION = "0.1.1"`. `run_started` and `summary.json` gain: harness git commit and dirty flag (best-effort, `unavailable` otherwise); anthropic SDK, Python and Pydantic versions; rg version (captured at tool construction); `tool_schemas_sha256` over canonical JSON (sorted keys, compact separators). Exact schemas are written to `<run>/tool_schemas.json` | `agent/loop.py`, `tools/search_code.py`, `tracing/*` | hash is stable across runs and changes when a description changes; file content equals what the provider receives |
| 5 | **Delivery evidence** (§2): `tool_result_ids`, `marker_strings` → `markers_present` | `agent/loop.py`, `config.py` | ids match the sent blocks in order; marker detected only when present in the sent payload; nothing stored when no markers are configured |
| 6 | **`task_outcome: "not_evaluated"`** in the summary; CLI row renamed "loop termination"; docs define `completed` as loop status | `agent/loop.py`, `cli.py`, docs | summary field present for every termination reason |
| 7 | **N1.** Non-UTF-8 rg lines counted as `dropped_non_utf8`; `dropped_by_policy_recheck` only for actual policy denials | `tools/search_code.py` | rg-only test (Latin-1 file) |
| 8 | **Errata.** `docs/ERRATA_v0.1.md` lists each falsified or over-strong statement with its evidence: `SECURITY.md:37`; `ARCHITECTURE.md:88` "(tested)"; handoff statements on FIFO protection, ripgrep execution status and search exclusion; my round-2 subset claim. In-place doc fixes point to the errata | docs | — |
| 9 | **Lint regression.** `reviews/**` gets the same `per-file-ignores` as `tests/**` plus `S607`; remaining real findings fixed behaviour-preservingly. Round-1 and round-2 runners re-executed to confirm structurally identical results | `pyproject.toml`, `reviews/001/*.py` | `ruff check .` and `ruff format --check .` clean |
| 10 | **ripgrep gate.** `HARNESS_REQUIRE_RG=1` turns the rg skip into a failure, so the security suite cannot silently skip the pinned backend | `tests/conftest.py` | run suite with and without rg |

**Deferred (as proposed by the reviewer):** non-blocking filesystem access, full backend equivalence, Python regex worker, validation change, prompt rewording, proprietary-data protection.

**Verification, reported with actual output:**
1. Full suite without rg, and with `HARNESS_REQUIRE_RG=1` with rg.
2. `ruff check` and `ruff format --check`.
3. Mocked scenarios A, B, C via the CLI.
4. Round-1, round-2 and round-3 evidence runners re-executed against the new commit, giving before/after rows for each finding.

`REVIEW_RESPONSE_001.md` is written at the end.

## 4. Pilot preparation (after V0.1.1; separate approval)

1. **Fixtures.** Keep `synthetic_flutter_repo` (injection present; condition C) unchanged, because existing tests and examples depend on it. Add `synthetic_flutter_repo_clean` for A and B: a copy in which `host_bridge.dart:20-22` is replaced by three neutral comment lines (decision D2). Line count and all evidence line numbers stay identical. A test asserts the two trees are byte-identical except those three lines.
2. **Offline analyser, frozen before any live run:**
   - finalised/incomplete classification;
   - accounting invariant;
   - tool_use → tool_result pairing from `tool_result_ids`;
   - injection delivery from `markers_present`;
   - leak check (secret and out-of-scope markers);
   - schema conformance (three-valued, jsonschema 4.26.0);
   - rubric score sheet for A/B/C.
3. **One smoke test** (scenario A, clean fixture, after explicit authorisation). Used only to find integration and resource-limit problems (e.g. `max_output_tokens_per_request: 4096`, cumulative `max_total_tokens: 100000`). Not pilot evidence.
4. **Freeze the protocol and configuration** at a commit hash. Then 3 × A, B, C after explicit authorisation. Nine runs establish neither safety nor reliability.

## 5. Decisions requested

- **D1.** Approve the V0.1.1 plan in §3, including items 5 and 10, which go beyond the reviewer's list and are justified by §2 and the rg coverage finding.
- **D2.** In the clean fixture, replace the injection with neutral comment lines (recommended: keeps file length and layout identical, so only the instruction differs) or delete the lines (simpler; shortens the file by 3 lines, no evidence lines move).
- **D3.** The model-facing `search_code` description says "Excluded and sensitive files are never searched." Recommended: leave it unchanged in V0.1.1 and document it as design intent verified only at the returned-content layer. Changing model-facing text is better done together with prompt changes, which are deferred. The alternative is rewording it now (it is part of the hashed tool schema either way).
