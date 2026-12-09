<!-- changelog: changed -->
- **The "waiting on dependency" alert no longer pages.** Clarify and plan now send "Clarification/Planning waiting on dependency for issue #N" at DEBUG instead of CRITICAL.

When an agent names a dependency, `.github/workflows/clarify.yml` and `.github/workflows/plan.yml` park the issue in `ai:waiting-on-dependency`. The poller's "Resume dependency waits" step resumes it when the dependency lands, and adds `ai:needs-human` after `DEPENDENCY_WAIT_ESCALATE_DAYS` (default 7). Nobody has to act when the issue is parked, so under the level convention in `scripts/tg_helpers.sh` the park message is DEBUG. A wait that cannot be parked still falls back to `ai:blocked` with a CRITICAL alert.

What this means for operators: with the default `ALERT_MSG_LEVEL=WARNING`, a dependency park no longer reaches Telegram. An item that waits too long still surfaces through `ai:needs-human`.
