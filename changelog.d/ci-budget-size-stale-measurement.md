<!-- changelog: fixed -->
- **The CI budget watcher now runs the workflow-size stale-measurement check even when it cannot read the checked-out commit's time.** Refs #12034, #11460 (issue #12036).

  - Since #12097, `scripts/ci_budget_watch.py` dates a workflow-size finding by the HEAD committer time. When that time could not be read, it skipped the check and opened the issue. It now falls back to this run's creation time: the earliest job `created_at` from the jobs list it already reads, so no new API call. When an issue for the same file was closed as completed more than 15 minutes after that time, within the re-file cooldown window, it logs the existing `CI_BUDGET_ISSUE ... action=stale_measurement` line and opens nothing. When both times can be read, the commit time still decides.
  - Workflow-size findings still get no re-file cooldown (#10166). When neither the commit time nor this run's jobs can be read, the issue is filed as before and no closed listing is read.

What this means for consumer repos: nothing to do.
