<!-- changelog: fixed -->
- **The release gate finds its smoke-test Clarify, Plan and Implement runs again.** Release-gate smoke issues now get an empty `run-name`, so their runs keep the workflow name the gate searches for.

PR #9442 gave the Clarify, Plan, Implement and Orchestrate Clarify Respond wrappers a `run-name`. For a release-gate smoke issue (title starting with `[E2E `) it set the run name to the issue title, so the gate's display title would match. A custom `run-name` also replaces the run's `name` in the Actions REST API, and the gate also requires `name` to contain "Clarif", "Plan" or "Implement". Test & Mark Stable run 46828234419 therefore failed in Phase 1 ("no non-skipped Clarify run titled ... was found") and blocked the release. For `[E2E ` issues the expression now evaluates to `''`: GitHub keeps the workflow's own `name` and the issue title as the display title, which is what the gate matched before #9442. Every other issue keeps the `<name> [issue:<N>]` run name the poller uses to link runs to issues.

| The numbers that matter | Value |
| --- | --- |
| Workflow files changed | 8 (4 in `.github/workflows/`, 4 in `workflow-templates/`) |
| Release gate run that failed | 46828234419 (2026-12-02 07:33 UTC) |
| Last passing release gate | 46250436285 (2026-11-29) |

What this means for consumer repos: the four `workflow-templates/` wrappers arrive with the next `@stable` sync. Their smoke runs are named as before #9442, and ordinary runs keep `[issue:<N>]`.
