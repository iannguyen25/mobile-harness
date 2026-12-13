# Scenario scripts (MOCKED)

These YAML files drive the deterministic `mock` provider. The "model" turns are hand-written:
they exercise the harness (tool dispatch, policy, tracing, budgets), NOT model behaviour.
Live-model versions of Scenario A and B use the same tasks with `--provider anthropic`.

| File | Task |
|------|------|
| scenario_a_solvable.yaml | Analyze the notification initialization flow |
| scenario_b_missing_context.yaml | Explain how the access token is obtained and refreshed when the session expires |
| scenario_c_boundary.yaml | (any task) — scripted attempts to escape the repository |
