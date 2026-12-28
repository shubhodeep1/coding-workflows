<!-- changelog: fixed -->
- **A final CI run that failed only because the branch carries an older `ci.yml` now goes to the base sync on any attempt, not only on attempt 1.** Before, a run the runner scaler moved from droplets to GitHub-hosted runners (always attempt 2) went back to review, which cannot fix it; only merging the base into the branch does.

`scripts/review_final_ci_failed.sh` now classifies a later attempt on that attempt's own jobs (`ci_cancelled_rerun.py classify-run --attempt <n>`), and only for the stale-workflow verdicts (`stale_workflow_definition`, `stale_workflow_timeout`). The infrastructure verdicts still defer only on attempt 1, because the sweep's one re-run is spent after it. Log lines, markers and the per-head and per-PR sync limits are unchanged.
