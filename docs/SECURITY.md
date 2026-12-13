# Security model and limitations — V0.1

These controls are **application-level checks in the harness process**. They are not an OS sandbox. The harness runs with the full privileges of the user who starts it.

## Enforced controls

| Control | Where | Tests |
|---|---|---|
| Exactly 3 read-only tools exposed. Unknown tool names are rejected before any dispatch. | `tools/registry.py` | `test_unknown_tool_rejected`, `test_registry_exposes_exactly_three_read_only_tools` |
| Strict argument validation (`extra="forbid"`, types, ranges, extension regex) | `tools/*.py` arg models | `test_malformed_tool_arguments_rejected`, `test_search_rejects_flag_like_extension` |
| Path rules: string only, no control chars or NUL, no backslash, ≤1024 chars, not absolute, no `~`, no drive or UNC prefix, no `..` component | `policy/access.py::_check` | `test_path_traversal_rejected`, `test_absolute_paths_rejected`, `test_malformed_paths_rejected` |
| Exclusion list matched against every path component (case-insensitive) | `policy/exclusions.py` | `test_sensitive_and_generated_paths_rejected`, `test_read_file_refuses_every_sensitive_path` |
| Symlinks never followed (any symlink component is denied; the walker lists but never descends them) | `access.py` (`lstat` walk), `tools/base.py::walk` | `test_external_symlinks_rejected`, `test_internal_symlink_*`, `test_listing_never_exposes_*` |
| Realpath containment check after the rules above | `access.py::is_within_root` | covered by traversal and symlink tests |
| Shared boundary: list, read and both search backends use the same policy, and every search hit is re-checked | `search_code.py` (`policy.check(rel)` per match) | `test_policy_is_shared_by_all_tools`, `test_search_isolation_and_exclusions` |
| ripgrep runs with a fixed argv and no shell. The query goes after `-e`, the path after `--`. Flags: `--no-config --no-ignore --hidden --sort=path`, plus negative `--iglob` for every exclusion. The environment is reduced to `PATH`, `LC_ALL`. | `search_code.py::_rg_argv` | `test_search_query_cannot_inject_flags` (python backend run; **ripgrep variant skipped, rg not installed**) |
| Time and size limits: search timeout (kill), 8 MiB rg output cap, result-count caps, file-size cap, line and char caps | tools | `test_read_truncation_metadata`, `test_oversized_file_rejected`, `test_search_regex_extension_case_and_limit` |
| No transmission without `--authorize-transmission` for non-mock providers | `cli.py::investigate` | `test_cli_refuses_live_provider_without_authorization` |
| Secrets redacted from traces and terminal output. API keys are never read by harness code (the SDK reads them). Error messages from the SDK aren't propagated, only status and type. | `tracing/redact.py`, `anthropic_provider.py::_safe_message` | `test_redaction_of_secrets`, `test_trace_redacts_arguments`, `test_status_error_classification` |

## Exclusion list (version `2026-12-13.1`)

- **Directories:** `.git .hg .svn .dart_tool .pub-cache .pub .fvm .gradle .cxx .externalnativebuild .idea .vscode .symlinks build pods deriveddata ephemeral node_modules __pycache__ .venv venv`
- **Files:** `.env .env.* *.env .envrc *.pem *.key *.p8 *.p12 *.pfx *.jks *.keystore *.mobileprovision *.provisionprofile *.cer *.crt *.der *.gpg *.asc id_rsa* id_dsa* id_ecdsa* id_ed25519* key.properties local.properties google-services.json googleservice-info.plist firebase_options.dart credentials* *credentials.json service-account*.json *secret* .netrc .npmrc .pypirc .git-credentials *.sqlite *.db`
- Operators can add patterns with `tools.extra_excluded_patterns`.

Known false positives: `*secret*` and `credentials*` also block legitimately named source files (e.g. `secret_storage.dart`), and `build` blocks any directory named `build`. This is deliberate fail-closed behaviour. Such files show up as policy rejections in traces.

## Remaining limitations and unverified edge cases

1. **TOCTOU.** A path is checked, then opened. A local process that swaps a parent directory for a symlink between check and open could redirect a read. `read_file` uses `O_NOFOLLOW`, which only protects the *final* component. The walker and the Python search backend use `os.scandir`/`open` without `O_NOFOLLOW`, and the realpath check happens at authorization time. A threat model with a concurrent local attacker is out of scope for V0.1.
2. **ripgrep backend not executed in this environment.** No `rg` binary was available, so the 6 ripgrep-parametrized tests were skipped. The argv construction is reviewed but not executed.
3. **ripgrep glob semantics vs Python fnmatch.** Exclusions are passed as `--iglob=!<pattern>`. Gitignore-style glob semantics differ slightly from `fnmatch`. The per-match `policy.check()` re-check is what guarantees consistency, but excluded files may still be *read* by rg before being dropped (their content never leaves the harness).
4. **Hard links.** A hard link inside the root to a file outside it is indistinguishable from a normal file and would be readable. Exclusion patterns apply only to the in-root name.
5. **Case-insensitive filesystems.** Exclusion matching is case-insensitive, but non-ASCII Unicode normalization (NFC vs NFD) is not handled.
6. **Content-level secrets.** The policy excludes files by *name*. A secret hard-coded in an ordinary source file is readable and will be sent to the provider in authorized live runs. Redaction applies to traces, not to model payloads.
7. **Regex cost.** The Python backend checks its timeout only between files, so a catastrophic-backtracking regex on one large file can exceed `timeout_seconds` (bounded by `max_file_size_kb`). rg uses a linear-time regex engine.
8. **Prompt injection.** Repository text is treated as untrusted *by instruction* in the system prompt. Because tools are read-only and path-restricted, the worst case is wasted calls or a misleading report, not a policy bypass. Whether a live model resists the planted injection in `host_bridge.dart` was **not measured** (no live run).
9. **Repository revision.** `git rev-parse`/`git status -- .` run on the authorized root. If the root is a subdirectory of a larger repo (as with `tasco_auto_core_v2`), git reads that repo's `.git` metadata. Only the commit hash and a changed-path count are recorded. File names are not.
10. **Process privileges.** Nothing prevents the harness process itself (or a bug in it) from reading other files. The guarantees cover only the model-facing tool surface.
