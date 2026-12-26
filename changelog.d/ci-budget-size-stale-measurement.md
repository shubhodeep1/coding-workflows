<!-- changelog: changed -->
- **The CI budget watcher no longer opens a workflow-size issue from a run created before the fix that closed the last issue for that file.** Refs #12034, #11460 (issue #12036).

  - `scripts/ci_budget_watch.py` dates a workflow-size finding by the earliest job `created_at` of this run (from the jobs list it already reads; no new API call) and runs the #11870 stale-measurement check on it, matched on the size marker alone. When an issue for the same file was closed as completed more than 15 minutes after the run was created, within the re-file cooldown window, it logs the existing `CI_BUDGET_ISSUE ... action=stale_measurement` line and opens nothing.
  - Workflow-size findings still get no re-file cooldown (#10166), and a run whose jobs could not be read files the issue as before.

What this means for consumer repos: nothing to do.
