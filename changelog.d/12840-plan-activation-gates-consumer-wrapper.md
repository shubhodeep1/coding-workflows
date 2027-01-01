<!-- changelog: added -->
- Consumer repositories on the `full` install profile get `ai-lint-plan-activation-gates.yml`, which runs the plan activation gates lint on pull requests that touch `docs/plans/**` through the new reusable `.github/workflows/lint_plan_activation_gates.yml` (support source at the wrapper's pinned commit, `contents: read`). Refs #12840, #12770.
