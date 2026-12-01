<!-- changelog: fixed -->
- **A judge `merge_with_followup` refused on failed required checks now names them instead of saying they are still running.**

When the review-blocked judge approved `merge_with_followup` but required check-runs on the head had already failed, the PR comment said the checks were "in flight" and stall recovery kept re-firing the judge. Now, when nothing is still running, the comment is headed "merge gated by failed required check-runs" and lists the failed checks. If every blocking run was cancelled or timed out, the judge reruns the failed jobs of that Actions run once per head (at most 3 runs per head). A red head that goes to the final-CI repair or hand-over is not affected.

What this means for operators: the comment tells you which checks to fix. Set `RB_JUDGE_SETTLED_CHECK_DIAGNOSTICS_ENABLED=false` to restore the old comment and turn off the rerun. Logs `RB_JUDGE_SETTLED_CHECKS`.
