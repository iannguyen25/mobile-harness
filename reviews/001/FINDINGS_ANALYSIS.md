# Independent Technical Review #001: Round 1 findings analysis

**Status: investigation only.** No harness source, tests, prompts or docs were changed. Per the project owner's instruction ("defer corrective implementation until the project owner has reviewed the competing claims and evidence"), this document presents evidence, counterarguments and candidate resolutions for a decision. `REVIEW_RESPONSE_001.md` (Phase 4) will be written only after an implementation scope is approved.

| Item | Value |
|---|---|
| Reviewed commit | `7abc379ca06029905ac0af9eb118c26811e60eed` (`origin/main`, "Init"). Local annotated tag `v0.1.0` added; nothing pushed |
| Environment | macOS Darwin 25.6.0 x86_64, Python 3.12.9, anthropic SDK 2.20.0 |
| ripgrep | `ripgrep 14.1.1 (rev 61d7353012)`: the binary **embedded in Claude Code**, exposed as `rg` through a wrapper script in a temporary directory. Nothing was downloaded or installed. Results may differ with other rg builds or versions; an independent rg install would strengthen every rg claim below |
| Baseline suite | without rg: `182 passed, 6 skipped`; **with rg: `188 passed`**. The 6 previously skipped ripgrep tests now pass (`evidence/environment.txt`) |
| Live API | **Not used.** All "provider" experiments use the mock provider or the real SDK over a local `httpx2.MockTransport` |
| Repositories used | temporary synthetic repositories only. No TASCO, parent-app or backend source accessed |

Evidence files (reproducible, see [Reproduce](#reproduce)):
- `evidence/results_baseline_7abc379.json`: 22 reproduction cases (`repro.py`), each run in its own process with a 20 s hard kill.
- `evidence/experiments_baseline_7abc379.jsonl`: 11 falsification/boundary experiments (`repro2.py`).

Legend: **Observed** = directly measured here. **Inferred** = derived from code reading, not executed. **INCONCLUSIVE** = evidence insufficient.

---

## Summary of verdicts

| ID | Reviewer severity | Verdict | My severity (current research objective) | Key evidence |
|---|---|---|---|---|
| HARNESS-001 | High | **CONFIRMED** (read_file); search side mostly not reproduced | Medium | `read_file` on a FIFO did not return in 20 s; rg explicit FIFO path waits for the 3 s timeout |
| HARNESS-002 | High | **PARTIALLY CONFIRMED**, with a different mechanism | Medium | Directory search: size limit equivalent. Explicit-file search: rg ignores the size limit and the NUL rule. Three binary-rule divergences in **both** directions |
| HARNESS-003 | High (pre-proprietary) | **3a CONFIRMED · 3b CONFIRMED as behaviour, DISPUTED as a synthetic-run defect · 3c CONFIRMED · 3d PARTIALLY CONFIRMED** | 3a Medium (High before any programmatic runner); 3b/3c proprietary blockers; 3d Low | Real `AnthropicProvider` request reached the transport with `transmission_authorized=False` |
| HARNESS-004 | Medium | **CONFIRMED** (coercion exists); practical frequency **INCONCLUSIVE** | Low–Medium (measurement validity) | `"1"`, `1.0`, `True` accepted as int; `"true"`, `1` as bool |
| HARNESS-005 | Medium | **CONFIRMED, and worse than stated** | Medium | `(a+)+$` on a 32-byte file: no result after 20 s with `timeout_seconds=1`. 20 000-file enumeration: 4.16 s with 0.01 s timeout |
| HARNESS-006 | Medium | **CONFIRMED**; reachability of two sub-cases with the real API **INCONCLUSIVE** | Medium | Interrupt/internal error mid-batch: `proposed 3 = executed 1 + rejected 0`. Tools **executed** under `end_turn` and `pause_turn` |
| HARNESS-007 | Medium | **CONFIRMED** | Medium (metric semantics) | `"I don't know."`, 0 tool calls → `completed`, exit 0 |
| HARNESS-008 | Low | **PARTIALLY CONFIRMED** (wording ambiguity); behavioural effect **INCONCLUSIVE** | Low | `prompts/system_v0.1.md:10` vs `:37`, `:51` |

Additional issues found during the investigation that the reviewer did not raise are listed in [N1–N4](#additional-findings-not-raised-by-the-reviewer). Three of them correct claims I made in the original V0.1 handoff.

---

## HARNESS-001: Blocking special files

**Claim:** `ReadFileTool` opens an entry before checking that the descriptor is a regular file, so a FIFO can block before `fstat`.

**Code (baseline):** `src/harness/tools/read_file.py:49-64`. `os.open(target, O_RDONLY|O_NOFOLLOW)` at :51, `os.fstat(fd)` at :60. There is no `O_NONBLOCK` and no `lstat` type check before `open`. `open(2)` on a FIFO for reading blocks until a writer appears.

**Observed:**

| Case | Result |
|---|---|
| `read_file` on `lib/pipe.dart` (FIFO) | **no result after 20 s, process killed** (`h001_read_fifo`) |
| Same, then SIGINT after 2 s | exited 0.04 s after SIGINT with `KeyboardInterrupt` (`e_fifo_sigint`). The hang is operator-interruptible |
| `search_code` (Python) with path = the FIFO | returns immediately, 0 matches (`h001_search_fifo_python`). `Path.is_file()` is false, the walker's `scandir` fails, and no file is opened |
| `search_code` (rg) with path = the FIFO | rg blocks on it; the harness kills rg at `timeout_seconds` (3 s) → `ok:true, timed_out:true` (`h001_search_fifo_ripgrep`). Bounded, but misreported as a partial search rather than "not a regular file" |
| Directory search containing a FIFO (both backends) | FIFO skipped, normal result (`h001_search_dir_with_fifo_*`) |
| `read_file` on a Unix socket | fails immediately, `unreadable` (`e_unix_socket`) |
| Candidate fix mechanism: `open(O_RDONLY\|O_NOFOLLOW\|O_NONBLOCK)` on a FIFO | returns in 0.000 s; `fstat` reports FIFO (`e_fifo_nonblock_open`) |

**Inferred (not executed):**
- The Python search backend opens walker-listed files with plain `open()` (`search_code.py:257`). A file swapped for a FIFO between walk and open would block it the same way. This is a TOCTOU race; I did not construct a deterministic reproduction.
- Character and block devices cannot be created inside the root without privileges (`mknod`), so in practice a FIFO is the blocking special file.

**Counter-evidence / conditions:**
- **Git cannot carry a FIFO.** `git add` of a FIFO exits 0 but stores nothing (`e_git_cannot_store_fifo`: empty index). A FIFO therefore cannot arrive through repository content. It requires a local process with write access to the checkout. The agent cannot create one (its tools are read-only).
- The hang is not silent data exposure. It is an availability failure, interruptible by Ctrl-C in interactive use.
- It becomes serious for **unattended** runs, such as the repeated-run baseline recommended in the V0.1 handoff, where nobody presses Ctrl-C and the CLI has no overall wall-clock limit.

**Why I rate it Medium, not High:** the precondition is local write access, not untrusted repository content. The impact is availability only. It remains worth fixing because it breaks the "every tool call is bounded" property the harness claims, and the fix is small and its mechanism has already been tested (`e_fifo_nonblock_open`).

**Candidate resolution:** a shared `open_regular_file()` helper:
- `lstat` pre-check (S_ISREG), then `os.open(..., O_RDONLY|O_NOFOLLOW|O_NONBLOCK)`, then `fstat` S_ISREG check;
- used by `read_file`, the Python search backend, and an explicit-path pre-check in `search_code` (also fixes the misleading rg `timed_out`).

*Trade-offs:* `O_NONBLOCK` has no effect on regular-file reads, and no Windows support is claimed. A residual race remains between `lstat` and `open`, but `O_NONBLOCK` plus `fstat` covers it.

**Falsification test for the fix:** the same `h001_read_fifo` case must return `not_a_file` within 1 s, under a hard subprocess timeout.

---

## HARNESS-002: Search backend inconsistency

**Claim:** the backends do not enforce the same rules; in particular rg does not enforce `max_file_size_kb` equivalently.

**Code:**
- rg: `--max-filesize={kb}K` (`search_code.py:139`); rg's own binary detection; policy re-check only (`:201-204`).
- Python: size filter at enumeration (`:241`) and after reading (`:261`); `is_probably_binary` on the first 8192 bytes (`:261`, `base.py:125-137`); extension rule `BINARY_EXTENSIONS`.

**Observed** (`h002_matrix_*`, `max_file_size_kb=1`, same synthetic files, both backends):

| Property | Directory search | Explicit file path | Verdict |
|---|---|---|---|
| File = 1024 B (at limit) | both match | — | equivalent |
| File = 1025 B / 2048 B | both skip | **rg matches the 2 KB file; Python skips** | **diverges for explicit paths only** |
| NUL in first bytes | both skip | **rg returns a match; Python skips** | **diverges for explicit paths** |
| NUL at byte ~20 000, match on line 1 (`max_file_size_kb=256`) | **Python returns the match; rg returns none** | — | **diverges (opposite direction)** |
| Text file named `*.png` | **rg matches; Python skips** (extension rule) | **rg matches; Python skips** | diverges |
| Latin-1 (invalid UTF-8) line | both return 0 | both 0 | equivalent output, **different reasons** (Python: "binary"; rg: JSON `bytes` line dropped and counted as `dropped_by_policy_recheck`, see N1) |
| `.env`, `Secret_Notes.TXT`, `build/gen.txt` | both exclude | — | equivalent **for these cases** |
| Result limits (`max_results` exact / over / capped by config) | identical `returned`, `truncated`, `max_results_capped_to` (`h002_limit_*`) | | equivalent |
| Timeout reporting (`timeout_seconds=0.05`, 4000 files) | Python `truncated:true, timed_out:true`; rg `truncated:false, timed_out:true` (`h002_timeout_flags_*`) | | **flag semantics diverge** |
| Timeout enforcement | rg: process killed (hard). Python: cooperative, see HARNESS-005 | | diverges |

**Assessment of the reviewer's specific claim:**
- "rg does not enforce max_file_size_kb equivalently" is **false for directory searches** (tested at 1024/1025/2048 B).
- It is **true for explicit file paths.** rg applies `--max-filesize` only to files found by directory traversal (observed with rg 14.1.1).
- The reviewer was right about the outcome but under-specified the conditions. They also missed that the Python backend is the **weaker** one for late NUL bytes. My original binary detection only samples 8 KiB, in both search and `read_file`: `e_read_file_late_nul` shows `read_file` returning such a file as text.

**Not established:**
- Sensitive-file exclusion equivalence beyond the tested names. rg's `--iglob` semantics are not fnmatch, so names with brackets, Unicode case folding or path-component edge cases were not tested. **INCONCLUSIVE** beyond the tested set.
- I do not claim backend equivalence.

**Security relevance:** in every tested case no excluded or sensitive file was returned by either backend. Every rg hit is re-checked by `AccessPolicy.check()`. Observed divergences are in **content admission** (size/binary) and **reporting**, which affects experimental comparability more than confidentiality. That is why I rate it Medium, not High. It would be High if an exclusion divergence were found.

**Alternative mitigation (zero code):** pin experiments to one backend (`--search-backend ripgrep`; already recorded as `search_backend` in `summary.json`) and treat the Python backend as a test-only fallback. This removes cross-backend comparability as an experimental confound, but does not fix explicit-path size and binary admission under rg.

**Candidate resolution:**
1. One shared content-admission function: regular file, size ≤ limit, binary = extension **or NUL anywhere in the bounded content or invalid UTF-8**.
2. Use it in `read_file`, the Python backend, **and as a post-filter on every rg hit file** (cached per path), so rg results ⊆ admissible set.
3. Report `truncated` uniformly (`truncated = limit hit OR timeout OR output cap`) with a `truncation_reason`.

*Trade-offs:*
- The rg post-filter adds one bounded read per matched file.
- Full-content NUL/UTF-8 checks make Python and `read_file` reject some files they currently accept. Latin-1 sources would become unreadable; they already yield 0 rg matches.

---

## HARNESS-003: Data-protection boundaries

### 3a. Transmission authorization is enforced only in the CLI: **CONFIRMED**

**Code:**
- `cli.py:161-168` gates non-mock providers.
- `Agent.__init__` defaults `transmission_authorized=False` (`loop.py:74`), but the value is only **recorded** (`loop.py:107`, `_summary`). It is never checked.

**Observed:**
- `e_anthropic_provider_without_authorization`: the **real `AnthropicProvider`** through the real SDK serializer, with `transmission_authorized=False`, sent `POST /v1/messages` (captured by a local MockTransport). The run ended `completed` and the summary honestly says `transmission_authorized: false`.
- `h003_programmatic_authorization`: same result with a renamed mock provider.
- **My own test suite encodes the gap:** `tests/test_anthropic_provider.py:206` constructs `Agent(...)` with `AnthropicProvider` and no authorization, and passes.

**Counterargument:** the CLI is the only shipped entry point, and "programmatic use" is not a documented interface.

**Why the counterargument is weak:** the V0.1 handoff's recommended next step is a repeated-run runner, which would most naturally call `Agent.run()` directly and silently bypass the gate. Severity is Medium now and High before any programmatic runner or proprietary repository.

**Candidate resolution:**
- `Agent.run()` refuses (new termination reason, e.g. `transmission_not_authorized`, before any request) when the provider transmits externally and authorization is false.
- "Transmits externally" is a provider attribute that is fail-closed: unknown providers are treated as external; only `MockProvider` declares `False`.
- The existing test must then pass `transmission_authorized=True`. That is a correct change to the test's setup, not a weakened assertion.

### 3b. `ToolResult.to_model_payload()` sends source without content redaction: **CONFIRMED as behaviour; DISPUTED as a defect for synthetic runs**

**Observed (`h003_output_sanitization`):** a synthetic file containing `sk-ant-api03-REPRO…` was sent verbatim to the (mock) model.

**Counterargument:**
- Sending source to the model is the harness's purpose, and the spec's control is the explicit authorization (3a), not content transformation.
- Applying the existing trace-redaction regexes to payloads would **corrupt code evidence.** The `token = <value≥6 chars>` pattern would rewrite ordinary code such as `token = getToken()` (inferred from `redact.py:19`; the synthetic `auth_interceptor.dart` uses tokens). That would distort the very investigations being measured.

**Conclusion:**
- For synthetic repositories (no real secrets), this is not a defect.
- For proprietary repositories it is a **blocker**: credentials embedded in ordinary source files (not caught by the filename exclusions) would be transmitted. Listed under proprietary blockers. No DLP in V0.1.1.

### 3c. `TraceRecorder.write_text()` writes the final response without sanitization: **CONFIRMED**

**Code:** `recorder.py:100-105` (`write_text`) and `:93-98` (`write_json`) bypass `sanitize()`, which `emit()` applies (`:81`).

**Observed:** the secret quoted by the model in its final answer appears verbatim in `final_response.md` but not in `events.jsonl` (`h003_output_sanitization`). The CLI also prints the final text unredacted (`cli.py:201-202`).

**Trade-off:**
- Redacting the final answer modifies the primary research artifact.
- The same `token =` false-positive risk applies, but here it affects only the stored copy, not the model's evidence.

**Options:**
1. Apply `redact_text` (no truncation) to persisted text.
2. Store raw only when an opt-in flag is set.

Low for synthetic runs; proprietary blocker.

### 3d. `summary.json` sanitized differently from events: **PARTIALLY CONFIRMED**

**Observed:**
- With a provider whose error message contains a key, the key appears in `summary.json` (via `termination_detail`, `loop.py:315-316`) but is redacted in `events.jsonl` (`h003_summary_vs_events`).
- **However, with the shipped `AnthropicProvider` the path is not reachable** in the tested case. `_safe_message` (`anthropic_provider.py:109-111`) reduces errors to `HTTP 400 invalid_request_error`; a secret in the API error body appeared in neither file (`e_anthropic_error_message_exposure`).

**Conclusion:** a real inconsistency in the recorder (Low). Reachable through custom or mock providers today. The fix is trivial: recursive redaction without truncation in `write_json`.

---

## HARNESS-004: Strict versus coercive validation

**Code:** `ToolArgs.model_config = ConfigDict(extra="forbid", frozen=True)` (`base.py:19-20`). There is no `strict=True`, so Pydantic lax mode applies.

**Observed (`h004_coercion`):**

| Input | Accepted? |
|---|---|
| `start_line: "1"` | accepted |
| `start_line: 1.0` | accepted |
| `start_line: true` | accepted |
| `max_depth: "2"` | accepted |
| `regex: "true"` | accepted |
| `regex: 1` | accepted |
| `path: 5` | rejected (`invalid_arguments`) |

**Counter-evidence:** the coercion is semantically sensible in the tested cases. `regex:"false"` behaved as `False` (1 match) and `regex:1` as `True` (2 matches) (`e_coercion_effect_on_execution`). No case was found where coercion changed behaviour incorrectly.

**The actual problem** is measurement validity and contract clarity:
- The advertised JSON Schema says `integer`/`boolean`, but the harness accepts strings and booleans for integers.
- So the `validation:invalid_arguments` rate under-counts schema violations, and "malformed tool call" metrics depend on undocumented Pydantic coercion rules.

**Not established:** how often a real model emits such inputs. **INCONCLUSIVE** without live runs.

**Subtlety against naive strictness:** JSON Schema treats `1.0` as a valid `integer`. Pydantic `strict=True` would reject it, making the harness stricter than its advertised schema.

**Options (owner decision):**

| Option | Behaviour | Trade-off |
|---|---|---|
| A. `strict=True` on tool args only (config stays lax, because `${ENV}` expansion yields strings) | rejected inputs become visible `invalid_arguments` events the model can correct | changes model-visible behaviour; rejects `1.0` |
| B. Keep lax, but record `coerced_fields` in the trace | robustness unchanged; coercion becomes measurable | the contract is still looser than the schema |
| C. Strict, but accept integral floats | closest to JSON Schema semantics | slightly more code |

My recommendation is **A**, documented, with a regression test per row of the table above. The deciding argument is that the schema shown to the model should be the contract that is enforced. B is the better choice if the owner prefers to measure first.

---

## HARNESS-005: Cooperative versus hard timeout (Python backend)

**Code:**
- Enumeration builds the full file list before any deadline check (`search_code.py:234-241`).
- The deadline is checked only between files (`:250`).
- `pattern.search()` runs per line with no interruption (`:263-264`).

**Observed:**

| Case | Result |
|---|---|
| `(a+)+$` regex, file `"a"*30 + "!"` (32 bytes), `timeout_seconds=1` | **no result after 20 s, killed** (`h005_regex_backtracking`) |
| Same, SIGINT after 3 s | exited 0.04 s after SIGINT (`e_redos_python_sigint`). CPython's regex engine checks signals, so the operator can interrupt |
| Same pattern, **ripgrep backend** | 0.29 s, correct 0 matches (`e_redos_ripgrep`). rg's engine is linear-time |
| 20 000 files, `timeout_seconds=0.01` | **4.16 s** before returning `timed_out` (`h005_enumeration`) |

**Correction of my own documentation:** `docs/SECURITY.md:37` states the overrun is "bounded by `max_file_size_kb`". **That is false.** A 32-byte input is enough for an unbounded overrun, because catastrophic backtracking is exponential in the line length, not proportional to file size.

**Conditions:** only the Python backend (no rg on PATH, or `--search-backend python`), with `regex=true` and a pathological pattern. A prompt-injected repository comment could plausibly induce such a pattern, but that is not tested with a real model. Literal searches use `re.escape` and cannot backtrack catastrophically (inferred).

**Candidate resolutions (smallest first):**
1. Check the deadline during enumeration (lazy iteration) and per line. Cheap; fixes the enumeration overrun. It does **not** bound a single catastrophic `search()` call.
2. Run Python-backend **regex** matching (only `regex=true`) in a child process that does no filesystem access and receives already-admitted text, killed at the deadline (same model as rg). This is a hard bound at ~60 lines and one process spawn per regex search.
3. Alternative: the third-party `regex` module's `timeout=` parameter. A new dependency outside the specified stack.
4. Alternative: refuse `regex=true` when rg is unavailable. Zero infrastructure, but creates a capability difference between backends (conflicts with HARNESS-002 comparability).

My recommendation is 1 + 2, or 1 + an explicit documented cooperative-timeout statement if the owner prefers to pin experiments to rg.

---

## HARNESS-006: Tool-call accounting

**Documented invariant:** `proposed = executed + rejected` "(tested)" (`docs/ARCHITECTURE.md:88`). The tests only exercised paths where it holds, so the "(tested)" label reflects selection bias in my own test design.

**Observed:**

| Scenario | Termination | proposed / executed / rejected | Invariant | Tools actually started |
|---|---|---|---|---|
| KeyboardInterrupt during 2nd of 3 executions (`h006_interrupt_during_batch`) | interrupted | 3 / 1 / 0 | **broken** | 1 (the 2nd started, never completed) |
| Internal error while authorizing 2nd of 3 (`h006_internal_error_mid_batch`) | internal_error | 3 / 1 / 0 | **broken** | 1 |
| `stop_reason=end_turn` **with** tool calls (`h006_stop_end_turn`) | completed | 2 / 2 / 0 | holds | **2: tools executed** |
| `stop_reason=pause_turn` **with** tool calls (`h006_stop_pause_turn`) | completed | 2 / 2 / 0 | holds | **2: tools executed** |
| `stop_reason=refusal` **with** tool calls (`h006_stop_refusal`) | model_refusal | 0 / 0 / 0 | holds trivially | 0. Not executed (correct), but **the calls are invisible** in accounting |

**Cause:**
- Tool calls are executed whenever `response.tool_calls` is non-empty, regardless of `stop_reason` (`loop.py:237-270`). Only refusal and `max_tokens` are checked first.
- `tool_calls_executed` is incremented after `execute()` returns (`loop.py:405`). Calls pending when an exception unwinds are not counted anywhere (`loop.py:133-145`).

**Reachability with the real API: INCONCLUSIVE.** I expect the Messages API to report `stop_reason="tool_use"` whenever client tool_use blocks are present, and `pause_turn` arises with server tools, which this harness does not use. That would make the `end_turn`/`pause_turn` cases unreachable through `AnthropicProvider` today. I could not verify this without live calls, and a mid-stream refusal containing a partial tool_use is plausible but unverified. Regardless of reachability, executing tools in a non-`tool_use` state violates the reviewer's (and my) stated rule and costs little to forbid.

**Candidate resolution:**
1. Execute tools **only** when `stop_reason == tool_use`. Otherwise propose and reject each call (new category `response_state`, code `= stop reason`) and terminate with the existing reason.
2. Add `aborted`: calls pending when the run is interrupted or fails internally get a `tool_execution_aborted` event (with `started: true/false`) and a counter. The invariant becomes `proposed = executed + rejected + aborted`.
3. Regression tests for all five rows.

*Trade-off:* a new event type and counter (a schema change for trace consumers). There are no consumers yet.

---

## HARNESS-007: Execution status versus task success

**Observed:**
- `e_completed_without_investigation`: final text "I don't know.", 0 tool calls → `termination_reason: completed`, CLI exit code 0 (`README.md:74`).
- The mocked Scenario C also ends `completed` with 9 of 10 calls rejected.
- `completed` means only "end_turn with non-empty text" (`loop.py:243-246`).

**Counterargument:** the docs never claim `completed` means correct. True, but nothing says it doesn't either. Exit code 0 and the word "completed" invite exactly the misreading of "completion rate" as "success rate" in aggregated experiments.

**Candidate resolution (no evaluator):**
- Docs: define `termination_reason` as loop-termination status.
- Add `"task_outcome": "not_evaluated"` to `summary.json`.
- Relabel the CLI row "loop termination".
- Do not rename `completed`: that would break trace compatibility for no information gain.

---

## HARNESS-008: Missing-context reporting

**Observed (text):**
- `prompts/system_v0.1.md:10`: "You cannot see, and **must not ask for**, anything outside it."
- That conflicts on a plain reading with `:37` ("list it as missing evidence") and the required section `:51` "External Dependencies Requiring Clarification".

**Alternative reading:** "ask for" may be read as "request access via tools", in which case there is no contradiction. The ambiguity is real either way.

**Behavioural effect: INCONCLUSIVE.** The only evidence of the agent's behaviour is mocked Scenario B, whose final answer is scripted and says nothing about model behaviour.

**Experiment that would decide it (needs operator authorization, synthetic repo):** N live runs of Scenario B per prompt variant (current wording vs "you may report missing context and ask the operator for clarification, but must never access anything outside the root"). Compare:
- presence of clarification requests;
- out-of-scope tool attempts (policy rejections).

**Candidate resolution:** reword in a **new prompt file** `system_v0.1.1.md` (version 0.1.1), keeping `system_v0.1.md` unchanged so V0.1 runs stay reproducible by prompt hash.

---

## Additional findings not raised by the reviewer

**N1. Mislabelled metric.** The rg backend counts matches on non-UTF-8 lines (JSON `bytes` instead of `text`) as `dropped_by_policy_recheck` (`search_code.py:198-200`). Observed: Latin-1 file → `dropped_by_policy_recheck: 1` under rg, `0` under Python. That is a data-quality bug in a security metric: it suggests policy drops that did not happen.

**N2. Weak binary detection in my original implementation.** Only the first 8 KiB is checked (`read_file.py:76`, `search_code.py:261`). See HARNESS-002 (late NUL).

**N3. False statements in my V0.1 documentation.**
- `docs/SECURITY.md:37` ("bounded by `max_file_size_kb`") is falsified by HARNESS-005.
- The handoff's description of `read_file` as protected by "`O_NOFOLLOW` and `fstat` on fd" omitted the FIFO case (HARNESS-001).
- `docs/ARCHITECTURE.md:88` "(tested)" overstated coverage (HARNESS-006).

**N4. A test encoding the authorization gap.** `tests/test_anthropic_provider.py:206` (HARNESS-003a).

**Update to the V0.1 handoff:** the ripgrep backend is no longer completely unexecuted. With the embedded rg 14.1.1, the 6 skipped tests pass (`188 passed`). HANDOFF_REPORT.md is left unchanged as the historical record.

---

## Candidate V0.1.1 scope, for owner decision (nothing implemented)

| # | Change | Findings | Needed for synthetic live verification? | Size |
|---|---|---|---|---|
| 1 | Core transmission check in `Agent.run()` (fail-closed provider attribute) | 3a, N4 | **Yes**, if any runner calls `Agent` programmatically | S |
| 2 | Execute only on `tool_use`; `response_state` rejections; `aborted` state | 006 | **Yes**: run metrics must be trustworthy | S–M |
| 3 | `task_outcome: not_evaluated`, docs/CLI wording | 007 | **Yes**: prevents misreading aggregated results | XS |
| 4 | Non-blocking regular-file open helper; explicit-path type check | 001 | Yes for unattended runs | S |
| 5 | Shared content admission + rg post-filter + uniform truncation flags; fix N1 label | 002, N1, N2 | Only if experiments may use both backends (else pin rg) | M |
| 6 | Deadline during enumeration; hard-bounded Python regex worker (or documented cooperative semantics) | 005 | Only if the Python backend is used in experiments | S / M |
| 7 | Validation semantics A, B or C + regression tests | 004 | Recommended (metric validity) | S |
| 8 | Redaction in `write_text`/`write_json` | 3c, 3d | No (synthetic); yes before proprietary | XS |
| 9 | New prompt file v0.1.1 with clarified wording | 008 | Optional; ideally decided by the A/B experiment | XS |
| 10 | Correct `docs/SECURITY.md:37`, `ARCHITECTURE.md:88` | N3 | Yes (docs must not state falsified claims) | XS |

**Remaining proprietary-repository blockers** (not addressed by any item above):
- content-level secrets in source are transmitted (3b);
- no data-retention/ZDR position documented;
- `final_response.md` may quote source verbatim;
- TOCTOU and hard links (`docs/SECURITY.md` §1–2);
- no live evidence of model behaviour under prompt injection.

A minimal future data-protection design can be proposed separately once the scope is agreed.

## Experiments proposed but not run (need owner authorization)

1. **Live synthetic smoke test** (`--authorize-transmission`, synthetic repo only): settles real-API reachability of HARNESS-006's stop-reason cases, and gives the first data on coercion frequency (HARNESS-004).
2. **Prompt A/B for HARNESS-008:** N runs per variant on Scenario B.
3. **Independent rg build:** rerun `run_all.py` with an officially installed ripgrep to check that the HARNESS-002 rows are not specific to the embedded 14.1.1 build.

## Reproduce

```bash
cd tasco-harness
# rg optional; without it the *_ripgrep cases report an error instead of a result
.venv/bin/python reviews/001/run_all.py . current 20          # writes reviews/001/results_current.json
for c in e_fifo_nonblock_open e_fifo_sigint e_unix_socket e_git_cannot_store_fifo \
         e_read_file_late_nul e_redos_ripgrep e_redos_python_sigint \
         e_anthropic_provider_without_authorization e_anthropic_error_message_exposure \
         e_completed_without_investigation e_coercion_effect_on_execution; do
  PYTHONPATH=src .venv/bin/python reviews/001/repro2.py $c
done
```

All cases create their own temporary synthetic repositories. The FIFO and catastrophic-regex cases are bounded by the runner's per-case hard timeout (or, in `repro2.py`, by SIGINT then kill). No network access is required: the provider experiments use a local MockTransport.
