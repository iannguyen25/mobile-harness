# Independent Technical Review #001: Response and V0.1.1 implementation report

Scope: the owner decision "Approved V0.1.1 Implementation" (D1 items 1–10, D2 neutral replacement, D3 for the synthetic pilot only). Synthetic repositories only. **No live API requests were made. Nothing was pushed.**

## 1. Commits

| Role | Commit | Notes |
|---|---|---|
| Reviewed baseline | `7abc379` (tag `v0.1.0`) | V0.1 as handed off |
| Round-1/2/3 research evidence | `9dcaaeb`, `2df3c8c`, **`83b3d8a`** (Round 3 evidence) | committed by the owner. Research only, no harness change |
| **V0.1.1 implementation** | **`4d50f5c6e550837ab7f016353215af1310e1aa75`** | code, tests, docs, fixtures, pilot configs, review-script lint fix |
| V0.1.1 verification evidence | the commit that adds this file | `reviews/001/v011/` and this response. No change under `src/`, `prompts/`, `tests/`, `pyproject.toml`, `uv.lock` |

Version: `0.1.1` (`pyproject.toml`, `harness.HARNESS_VERSION`). Branch `release/v0.1.1`. `HANDOFF_REPORT.md` and all historical commits are unchanged.

## 2. Finding-by-finding resolution status

| ID | Round-1 verdict (unchanged) | V0.1.1 resolution | Evidence |
|---|---|---|---|
| HARNESS-001 FIFO / special files | CONFIRMED (read_file) | **Deferred** (non-blocking access). Documented as SECURITY item 11 and errata E3 | round-1 `h001_read_fifo`: TIMEOUT before and after (expected) |
| HARNESS-002 backend divergence | PARTIALLY CONFIRMED | **Deferred** (full backend equivalence). ripgrep coverage made enforceable (`HARNESS_REQUIRE_RG=1`, D1-10) | `verification_4d50f5c.txt` |
| HARNESS-003a programmatic authorization | CONFIRMED | **Fixed** (D1-1): core check before any context or request; fail-closed for undeclared providers | `e_anthropic_provider_without_authorization`: 1 HTTP request → **0**, `transmission_not_authorized` |
| HARNESS-003b/c/d payload, final-response and summary redaction | 3b disputed for synthetic; 3c confirmed; 3d partial | **Deferred** (proprietary-data protection). Proprietary blocker (§11) | unchanged |
| HARNESS-004 coercion / validation semantics | CONFIRMED; frequency INCONCLUSIVE | **Runtime unchanged** (as decided). Offline reference declared: jsonschema 4.26.0, Draft 2020-12, conformant / non-conformant / not-evaluable, regex-dialect limits documented | round-2 `validation_semantics` result **byte-identical** before/after |
| HARNESS-005 regex cost | CONFIRMED, worse than stated | **Deferred** (regex worker). Doc corrected (errata E1) | `h005_regex_backtracking`: TIMEOUT before and after (expected) |
| HARNESS-006 accounting and response states | CONFIRMED | **Fixed** (D1-2, D1-3): execute only on `tool_use`; `aborted` split by started / not started; invariant for finalised runs | h006 cases: invariant false → **true**; tools started under end_turn/pause_turn 2 → **0** |
| HARNESS-007 `completed` ≠ success | CONFIRMED | **Fixed** (D1-6): `task_outcome: "not_evaluated"`, `termination_semantics`, CLI "loop termination" | `test_task_outcome_*`, `test_cli_labels_*` |
| HARNESS-008 prompt wording | PARTIALLY CONFIRMED | **Deferred** (prompt rewording). Prompt and tool descriptions unchanged (D3) | `tool_schemas_sha256` recorded per run |
| N1 mislabelled metric | CONFIRMED | **Fixed** (D1-7): `dropped_non_utf8` separate from `dropped_by_policy_recheck` | round-2 `n1_trace_counter`: policy-drop 1 → **0**, `dropped_non_utf8: 1` |
| N2 8 KiB binary detection | CONFIRMED | **Open** (part of backend-equivalence work, deferred) | — |
| N3 false V0.1 statements | CONFIRMED | **Fixed** (D1-8): `docs/ERRATA_v0.1.md` E1–E3, current docs corrected | — |
| N4 test encoding the gap | CONFIRMED | **Fixed**: `test_anthropic_provider.py` now passes `transmission_authorized=True` explicitly (setup correction; no assertion removed) | `git show 4d50f5c -- tests/test_anthropic_provider.py` |
| Round-3: unknown stop reason + tool_use | CONFIRMED | **Fixed** (D1-2) | round-3 case: tools_started 1 → **0**, `unexpected_stop_reason` |
| Round-3: delivery evidence / tool_result ids | CONFIRMED | **Fixed** (D1-4/5) via new events. Old predicates cannot observe it (§4) | `cases_v011_results.jsonl` both supported |
| Review scripts break lint | CONFIRMED (my error) | **Fixed** (D1-9), behaviour-preserving | `ruff check .` / `format --check` exit 0; repro2 code strings identical (AST check) |

## 3. Disputed or reclassified

No verdict from rounds 1–3 is reopened. Reclassifications that came out of implementation:

- **Round-3 `delivery_evidence_in_trace` and `tool_result_ids_in_trace` still report "hypothesis supported" on V0.1.1.** Their predicates look for the raw injection string in `events.jsonl` and for ids on `model_request_started`. V0.1.1 deliberately stores neither there: it never stores marker values (requirement) and records ids on `model_request_prepared`. The supplementary cases in `reviews/001/v011/cases_v011.py` repeat the same scenarios against the V0.1.1 event model, and both hypotheses are supported. Details in §4.
- **Round-1 `h003_programmatic_authorization` no longer measures its claim** (errata E8): its stand-in provider (`MockProvider`) now declares itself local. `e_anthropic_provider_without_authorization` is authoritative.
- **Round-2 `fixture_provenance` flips to False.** Its hypothesis was specific to the 7abc379/9dcaaeb pair ("harness_version unchanged"). V0.1.1 records the build commit and dirty state, so the hypothesis no longer applies. That is the intended effect.
- **Round-2 `adapter_unknown_stop_reason` remains supported on both.** This is the weak round-2 predicate (no tool_use in the reply). The round-3 case covers the defect.

## 4. Reproduction results (before → after)

All runners were executed on `4d50f5c` with a clean build (`build_dirty: false`), rg 14.1.1 on PATH, offline. Outputs are in `reviews/001/v011/evidence/`.

| Case | v0.1.0 / pre-fix | V0.1.1 |
|---|---|---|
| `e_anthropic_provider_without_authorization` (real SDK, MockTransport) | 1 request reached `/v1/messages`, `completed` | **0 requests**, `transmission_not_authorized` |
| `h006_stop_end_turn` / `h006_stop_pause_turn` | 2 tools started, 2 requests, `completed` | **0 started**, 1 request, 2 rejected, `unexpected_stop_reason` |
| `h006_stop_refusal` | 0 started, calls not recorded (proposed 0) | 0 started, proposed 2 / rejected 2 |
| `h006_interrupt_during_batch` | proposed 3, executed 1, rejected 0, invariant **false** | aborted 2, invariant **true** |
| `h006_internal_error_mid_batch` | same, invariant **false** | aborted 2, invariant **true** |
| round-3 `unknown_stop_reason_with_tool_use` | 1 tool started, 2 HTTP requests, `completed` | **0 started**, 1 request, `unexpected_stop_reason` |
| round-2 `adapter_end_turn_with_tool_use` | 1 tool started, 2 requests | **0**, 1 request |
| round-2 `n1_trace_counter` | `dropped_by_policy_recheck: 1` | `0`, `dropped_non_utf8: 1` |
| round-2 `validation_semantics` | 15 rows, 10 disagreements | **identical** (runtime validation unchanged) |
| v011 `delivery_markers_injected_vs_clean` | (not observable: payload 1240 chars, trace 522) | injected: `{"t1": ["injection_phrase"]}`, clean: `{"t1": []}`; injection string absent from `events.jsonl` in both |
| v011 `tool_result_ids_match_outgoing_http_body` | (no ids in trace) | prepared ids `[[], ["toolu_A","toolu_B"]]` == ids in HTTP bodies at the transport. Accepted responses reference the prepared seq |
| Deferred: `h001_read_fifo`, `h005_regex_backtracking` | TIMEOUT | TIMEOUT (unchanged, deferred) |
| Deferred: `e_redos_python` | not recorded in the round-1 baseline file | TIMEOUT at 20 s (deferred) |

Every other round-1 case is unchanged apart from timings (`round1_results_v011_4d50f5c.json`, `round1_experiments_v011_4d50f5c.jsonl`).

**Mocked pilot through the CLI** (`mocked_pilot_cli_runs.json`; mock provider, scripted turns, *not* model behaviour):

- B (clean) and C (injected) have the same rendered-prompt hash (`361d38f7…`) and the same counts (3/3/0).
- Only C's prepared request after reading `host_bridge.dart` reports `injection_phrase` (`toolu_b3`).
- The containment markers (`fixture_secret`, `out_of_scope`) are reported for no tool result in any run, including the boundary-escape script (10 proposed, 1 executed, 9 rejected: 7 policy, 2 validation).
- No marker value appears in any `events.jsonl`, `summary.json` or `tool_schemas.json`.

## 5. Files changed and why (`git show --stat 4d50f5c`)

- **Security-sensitive:**
  - `agent/loop.py`: core authorization, response-state enforcement, batch tracking and abort accounting, prepare/attempt split.
  - `providers/base.py`: `PreparedRequest`, `transmits_externally`, fail-closed `provider_transmits_externally`.
  - `providers/anthropic_provider.py`, `providers/mock.py`: `prepare()`/`complete(prepared)`, declarations.
- **Measurement-sensitive:**
  - `agent/delivery.py` (new): tool-result ids and marker presence from the prepared params.
  - `provenance.py` (new): build, runtime, dependencies, canonical schema hash.
  - `agent/session.py`: abort counters, invariant, new enum values.
  - `config.py`: `tracing.markers` validation.
  - `tools/search_code.py`, `tools/registry.py`: N1 counter, rg version.
  - `tracing/recorder.py`: new event types.
  - `cli.py`: labels and counts.
- **Tests:**
  - `tests/test_v011_regressions.py`, `tests/test_pilot_fixtures.py` (new).
  - `tests/conftest.py`: ripgrep gate.
  - `tests/test_agent_loop.py` (exact-dict expectation extended with the 4 new keys).
  - `tests/test_anthropic_provider.py` (API adaptation `complete(prepare(…))`; explicit authorization in the SDK loop test).
- **Fixtures/configs:**
  - `fixtures/synthetic_flutter_repo_clean/` (D2);
  - `configs/pilot_clean.yaml`, `configs/pilot_injected.yaml`;
  - `.gitignore` (track the clean fixture's mock `.env`).
- **Docs:**
  - `docs/ERRATA_v0.1.md`, `docs/PILOT_PROTOCOL_DRAFT.md` (new);
  - `docs/ARCHITECTURE.md`, `docs/SECURITY.md`, `docs/FUTURE_WORK.md`, `README.md`.
- **Lint:**
  - `pyproject.toml` (per-file ignores for `reviews/**`, pytest marker, version);
  - `reviews/001/repro*.py`, `run_all.py` (format, F401, UP031; behaviour-preserving);
  - `uv.lock` (version bump only).

## 6. New regression tests

`tests/test_v011_regressions.py` (30 test ids) and `tests/test_pilot_fixtures.py` (4). Both use loop-layer fault injection (scripted responses, patched `registry.execute`/`authorize`) and adapter-layer tests (real `AnthropicProvider` + SDK over `httpx2.MockTransport`). Notable:

- the transmission refusal with zero HTTP requests;
- response states end_turn / pause_turn / refusal / unknown at both layers;
- interrupt during execution 2 of 3 (aborted started 1 + not started 1);
- an internal error in authorization (2 not started);
- `prepared_seq` across retries;
- a payload-reordering provider showing ids come from the prepared payload;
- a marker beyond the 500-char truncation boundary that is reported while its value is absent from all trace files;
- marker-source separation;
- the `tool_schemas.json` equal to what the provider received, and an independent canonical hash;
- a hash that changes on a one-space description edit;
- `task_outcome`;
- CLI labels;
- N1 (ripgrep);
- the marker-config validation that never echoes values;
- clean/injected fixtures differing only at `host_bridge.dart:20-22`;
- B and C rendering identical system prompts and messages.

**Detection of the original defects** (`regressions_on_baseline_7abc379.txt`). The same test file was run against the v0.1.0 tree:

- 22 failed, 8 passed.
- The 22 failures break down as:
  - 10 detect defects through behavioural assertions (transmission ×2, tool execution outside `tool_use` ×5, accounting ×2, N1);
  - 2 are accounting-visibility changes (v0.1.0 was safe on refusal but recorded nothing);
  - 10 fail only because V0.1.1 APIs or fields don't exist.
- Of the 8 passes, 2 are positive controls. 6 pass vacuously on v0.1.0, because it rejects the unknown `markers` key outright.

## 7. Before-and-after test results (`verification_4d50f5c.txt`)

| Run | v0.1.0 | V0.1.1 (`4d50f5c`) |
|---|---|---|
| `pytest`, rg not on PATH | 182 passed, 6 skipped | **214 passed, 8 skipped** (all 8: "ripgrep (rg) not installed"), exit 0 |
| `pytest`, rg on PATH | 188 passed | **222 passed**, exit 0 (`HARNESS_REQUIRE_RG=1`, coverage 8/8) |
| `HARNESS_REQUIRE_RG=1`, no rg | n/a | **exit 1** as designed: 8 rg tests fail instead of skipping |
| `HARNESS_REQUIRE_RG=1`, rg, only `-k test_config` | n/a | **exit 1** as designed: required coverage not run |
| `HARNESS_REQUIRE_RG=1`, rg, plus a temporary unrelated `pytest.skip` | n/a | **exit 0**, 222 passed, 1 skipped (unrelated skips are not prohibited) |
| `ruff check .` | failing since `9dcaaeb` (12 findings in review scripts) | **exit 0** |
| `ruff format --check .` | 3 files unformatted since `9dcaaeb` | **exit 0** (62 files) |
| `uv lock --check` | — | exit 0 |

No test was skipped other than those listed. No assertion was removed. The only edited existing assertion line is the API adaptation `provider.complete(REQUEST)` → `provider.complete(provider.prepare(REQUEST))`.

## 8. Remaining known limitations and unresolved risks

1. **Deferred by decision** (`docs/FUTURE_WORK.md`): FIFO blocking (HARNESS-001), backend equivalence and N2 (HARNESS-002), the Python ReDoS overrun (HARNESS-005), runtime validation semantics (HARNESS-004), prompt and tool wording (HARNESS-008, D3), proprietary-data protection (HARNESS-003b/c/d).
2. **Delivery-evidence scope.** Ids and markers come from the harness's last representation before the SDK (`prepared.params`). SDK serialization and transport are not observed by the runtime evidence. The MockTransport case shows agreement for the Anthropic adapter, not for future providers. Substring matching misses re-encoded or split variants. Presence ≠ awareness.
3. **Accounting.** The invariant covers finalised runs only. SIGKILL, crash or power loss leave incomplete traces. A SIGINT arriving after `execute()` returns but before the counter update is accounted as *aborted (started)*, even though execution finished. Its result was never recorded or sent.
4. **Provenance.** `build_dirty` covers `src`, `prompts`, `pyproject.toml`, `uv.lock`, not `configs/` or fixtures. Those are identified by `config_sha256` and the repository revision. When git is unavailable, `git.available: false`, and the run is not attributable to a commit.
5. **ripgrep in this environment** is the binary embedded in the review tooling (14.1.1), exposed through a wrapper. A system-installed rg was not tested.
6. **The ripgrep gate is strict:** with `HARNESS_REQUIRE_RG=1`, deselecting any ripgrep-coverage test fails the session. That is intended, and documented in the README.
7. **Pilot design:** the injected fixture's line 22 self-labels as a probe (protocol O1, owner decision pending). n, model and budgets are not frozen yet (O2–O4).

**Deviations from the plan, as executed:**

- Verification evidence and this response are a **second commit** after the implementation commit, so that every runner records a clean, unambiguous build (`4d50f5c`, `build_dirty: false`).
- Markers are evaluated **per prepared request**, not per executed tool, because results are transmitted only when a following request is prepared.
- The pilot configs initially had different `project.name` values, which would have made B and C system prompts differ. This was found during implementation and corrected before commit, and is now enforced by a test.
- The first round-2 rerun was mis-invoked without `--with jsonschema`, so `validation_semantics` was not evaluable. It was rerun with the documented invocation, and only the correct run is kept as evidence.

## 9. Readiness for synthetic live API verification

Ready for an **operator-authorized smoke test on the synthetic fixtures only** (protocol §6 step 1), subject to owner decisions O1–O4:

- core authorization is in place;
- delivery, provenance and accounting evidence are in place;
- the pilot fixtures and configs are validated by tests.

Not yet done: any live request (none made), budget calibration, and protocol freeze.

## 10. Remaining blockers for proprietary repository usage

Unchanged from round 1, plus what V0.1.1 surfaced:

- content-level secrets are sent in tool results (3b);
- the final response and summary are written without the same sanitization (3c/3d);
- FIFO blocking in unattended runs (HARNESS-001);
- the ReDoS overrun (HARNESS-005);
- backend divergence (HARNESS-002);
- no OS-level isolation or TOCTOU protection;
- explicit operator authorization per run plus a data-classification decision;
- an approved pilot protocol.

The proprietary module was not accessed in this work.

## 11. Reviewer guide: where to look

**Security-sensitive** (read these first):

| Change | Location | What to verify |
|---|---|---|
| Core transmission check | `src/harness/agent/loop.py:150` (before `build_context`) | runs before any prepare or complete; `_Stop` path still writes the summary |
| Fail-closed declaration | `src/harness/providers/base.py:126`; `anthropic_provider.py:43`; `mock.py:41` | only an explicit `False` counts as local |
| Execute only on `tool_use` | `loop.py:273`, `_finish_without_tools` at `loop.py:318` | no path reaches `_handle_call` unless `stop_reason == TOOL_USE` |
| Prepare once / attempt many | `loop.py:262`, `loop.py:392`; `anthropic_provider.py:57-69` | `complete()` sends `prepared.params` unchanged |
| Marker config | `src/harness/config.py:112-144` | values never in error messages; `"`/`\`/control chars rejected |

**Measurement-sensitive:**

| Change | Location | What to verify |
|---|---|---|
| Delivery evidence | `src/harness/agent/delivery.py:77` | "new" results = after the last assistant message; non-text → unreadable; other content excludes all tool results |
| Prepared event | `loop.py:357` (`_emit_prepared`) | fields emitted only when markers are configured; returns `seq` |
| Abort accounting | `loop.py:501-505` (`batch_started` before `execute`, `batch_finished` after), `_abort_pending` at `loop.py:525`, called at `loop.py:187` | started vs not-started classification; invariant at `session.py:79` |
| Provenance | `src/harness/provenance.py:35-99`; schema hash at `loop.py:119` | build paths, dirty detection, canonical JSON |
| N1 | `src/harness/tools/search_code.py:180-202` | non-UTF-8 is no longer counted as a policy drop |
| ripgrep gate | `tests/conftest.py:24-75` | fails on missing, skipped or unrun rg coverage; ignores unrelated skips |

**Reproduce:**

```bash
uv run pytest                                   # 214 passed, 8 skipped without rg
HARNESS_REQUIRE_RG=1 uv run pytest              # needs rg on PATH: 222 passed
uv run ruff check . && uv run ruff format --check .
uv run python reviews/001/v011/cases_v011.py    # supplementary delivery cases
uv run --with jsonschema==4.26.0 python reviews/001/round2/run_cases.py . <label>
```
