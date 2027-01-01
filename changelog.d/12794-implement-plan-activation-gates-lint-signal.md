<!-- changelog: fixed -->
- **The Activation Gates check in `/implement-plan-ai` and `/implement-plan-claude` now counts lint warnings as failures and passes every bundled plan to one `--files`.** The check fails when `scripts/lint_plan_activation_gates.py` exits non-zero **or** prints any `::error` or `::warning` line, and rule (b) is always also checked by reading the plan.

Before this change the commands counted only a non-zero exit as a failure. The lint reports human actions inside `## Phases & Merge Strategy` or `## Implementation Steps` (rule (b)) as warnings that exit 0, so a plan that hid a human step in a phase passed the check and could be dispatched. The commands also said to pass one `--files` per bundled plan, but the script takes a single `--files` followed by every path, so a repeated flag linted only the last plan. Step 1 of `/implement-plan-claude` now says the two differences are steps 2 and 3; its sub-bullets are extra checks.

The change is in both the live `.claude/commands/` copies and the `workflow-templates/.claude/commands/` copies, and each pair stays byte-identical. Refs #12770.
