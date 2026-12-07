<!-- changelog: fixed -->
- **A review run that lost its GitHub-hosted runner is re-run once by the poller, without waiting for the stall ladder (Refs #10458).**

On 2026-12-01 an AI Review run in a consumer (run 46582705844) lost its hosted runner. GitHub failed the job about 44 minutes later with only the annotation `The hosted runner lost communication with the server. ...`. Nothing re-ran it until the 120-minute `ai:done` stall ladder fired, and the project's final validation was held for 89 minutes.

Each poll tick now runs `scripts/ci_cancelled_rerun.py review-runner-lost` right after standalone stall recovery. That applies to the full poller and to the idle-tick sweep, in consumer repositories and in coding-workflows. It lists the `ai-review.yml` and `internal-review.yml` runs created in the last 6 hours (up to 3 pages of 100 per wrapper) and takes each PR's newest run: the single associated PR of a `pull_request` run, or the `[pr:<N>]` run-name of a dispatched run, which counts only with its own wrapper's run-name and a head branch that is empty or the default branch (the same rule as the poller's `trusted_pr_named`). When that run failed and every failed job carries only runner-loss annotations (or `The operation was canceled.`), it re-runs the failed jobs once and logs `REVIEW_RUNNER_LOST_RERUN ... outcome=rerun reason=runner_lost`. It skips the run when:
- the PR has a newer review run, or the poller dispatched a review for it in the same tick;
- the run, a same-head `pull_request` review run, or another dispatched review run of the PR created after the head commit (with no `pull_request` review run on another head in between), was already re-run (`run_attempt` > 1);
- the PR is closed or a draft, or carries `[skip ai]`;
- a `pull_request` run's head is no longer the PR's head, or a dispatched run's PR head commit is dated after the run was created (a re-run keeps the head the run's gate job saw);
- a listing fails, or the default branch needed to trust a dispatched run cannot be read (nothing is re-run that tick).

`review_autofix.yml` dispatched directly (the poller's last-resort fallback) carries no PR run-name and is not covered; it still recovers through the stall ladder.

Any other failure annotation, or unreadable evidence, leaves the run to the stall ladder as before. There is no full re-run fallback.

The CI classifier (`classify_runner_shutdown`, `shutdown_only_annotations`) and `scripts/workflow_failure_heal.py` `RUNNER_LOST_ANNOTATION_RE` now also accept `The hosted runner lost communication with the server` (and `The hosted runner: <name> lost ...`). The CI classifier also accepts the self-hosted `The self-hosted runner: <name> lost communication with the server` text. So a CI job lost this way is re-run by the sweep as `runner_shutdown`, and `classify-cancelled-run` (used by `scripts/ci_final_status.sh`) treats a cancelled job carrying that text like one carrying the shutdown text.

| The numbers that matter | Value |
| --- | --- |
| Extra API calls, nothing to do | 2 runs listings per poll tick (one per 100 runs per review wrapper, at most 3; a missing wrapper answers 404), plus 1 repository read only when a review run failed, a PR-named dispatched run is listed and the poller has no memoized default branch |
| Extra API calls per candidate | 1 PR read, 1 git commit read for a dispatched run (or for a `pull_request` run with an already re-run dispatched sibling), 1 jobs read, at most 10 annotation reads, 1 `rerun-failed-jobs` POST; at most 5 candidates per tick, none started after 240 seconds |
| New repo variables | `REVIEW_RUNNER_LOST_RERUN_ENABLED` (default `true`; any value other than `true` turns the pass off with no API call) |
| New jobs, workflows or permissions | none (the poll step's existing `GH_PAT` is used; `ci_cancelled_rerun.py` is now staged with the poller's support scripts) |

What this means for operators: recovery still waits for GitHub's own lost-runner timeout and the next poll tick. A run whose runner is lost again on its re-run is not re-run a second time.
