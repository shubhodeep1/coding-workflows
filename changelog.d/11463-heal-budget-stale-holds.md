<!-- changelog: changed -->
- **Held heal issues no longer stop new workflow failures being filed.** On 2026-12-17 the heal intake refused four failure reports because all 10 open `ai:workflow-heal` issues were waiting for plan approval, several of them held for days by the pipeline WIP cap. Now an open heal issue whose plan approval has been held (WIP-cap hold or heal counterfactual hold) for `WORKFLOW_HEAL_STALE_HOLD_HOURS` (default 24) no longer counts against `WORKFLOW_HEAL_MAX_OPEN_ISSUES`. A new hard cap, `WORKFLOW_HEAL_MAX_OPEN_ISSUES_HARD` (default twice the open cap), still counts every open heal issue.

Every report the heal budget refuses now also leaves one comment on an open heal issue (the oldest one for the same workflow, else the oldest held one, else the oldest open one), so a dropped report is visible on GitHub and not only in Telegram. A retried intake does not post the same report twice.

What this means for operators: nothing to set. Raise `WORKFLOW_HEAL_STALE_HOLD_HOURS` to count held issues for longer, or set it very high to restore the old count.
