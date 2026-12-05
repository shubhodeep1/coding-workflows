<!-- changelog: changed -->
- **A held heal issue now closes when its workflow is red only for an unrelated reason.** Refs #10679 (finding AUD-002; issue #10704).

  - The stale auto-close of held heal issues (`heal-stale-decision` in `scripts/workflow_failure_heal.py`) used to keep an issue whenever any run after the anchor was red, even when the job the issue was about passed. Now a red run counts as "not a recurrence" when its job list shows `success` for every job that failed in the run the issue recorded (its `- **Failed run:**` lines). The match uses the exact job name or a matrix leg (`name (`). Once the window holds enough runs that are green or proven this way, the issue closes with the new reason `no_recurrence_other_failure` and a close comment saying the failing job has not failed again.
  - Fails closed (the issue stays open with `run_not_green`): no recorded failed run, or a recorded run with no failed job; a job list that cannot be read, or is cut off at 100 jobs; the job missing from a red run; or the job failed, timed out, was cancelled or was skipped there.
  - Reads are capped at `green_runs + 10` job lists per decision (15 by default). They happen only for held issues whose window is otherwise full and holds a red run. The `unblock_placeholder` purpose (the unblock judge) keeps the old all-green rule.
  - Switch: `HEAL_STALE_COUNT_UNRELATED_RED` (default `true`). `.github/workflows/orchestrate_poll.yml` forwards it from the repository variable of the same name. Set it to `false` to keep the earlier behaviour exactly.

What this means for consumer repos: after the next `@stable` sync, held heal issues stop waiting for an all-green branch when the branch is red for a different job.
