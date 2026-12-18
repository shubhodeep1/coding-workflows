<!-- changelog: changed -->
- **The "planning is waiting on open PR #N" alert now goes out at DEBUG instead of WARNING.** The pipeline resumes these issues on its own, so the alert no longer reaches a person by default.

When the planner finds an issue's work is already being delivered by an open PR, `.github/workflows/plan.yml` parks the issue, and the unblock judge resumes it after that PR merges. Nobody has to act, but the "Handle blocked planning output" step still sent the alert at WARNING, the level that means a person must act (`scripts/tg_helpers.sh`). On 2026-12-14 it reached the alert inbox for issue #11294. The alert and its `PLAN_BLOCKED_WAIT` log line now use DEBUG. Other planning blocks keep their levels: CI triage stays at WARNING, and human input stays at CRITICAL. When the unblock judge or its waits are turned off, the block still alerts at CRITICAL.

What this means for operators: you get one fewer alert that needs nothing from you. To see these alerts again, set `ALERT_MSG_LEVEL=DEBUG`.
