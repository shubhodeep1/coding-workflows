<!-- changelog: fixed -->
- **A reviewed PR whose newest CI run is green now merges even when GitHub hides an older cancelled CI run of the same commit.**

GitHub leaves some cancelled runs out of the list of runs for a commit, while the failed `lint` check of such a run stays on the commit. The review merge step then read that old `lint` as a failure of its own, refused the merge with `reason=required_checks_failed`, and sent the PR to another review. PRs #11998 and #12007 were held this way on 2026-12-25. The step now looks up each blocking run directly and lets the newer green run replace it when it was a cancelled CI run of the same commit. A CI run that really failed, and any run of another workflow or commit, still blocks the merge.

| The numbers that matter | Value |
| --- | --- |
| Extra GitHub reads, only when a merge would be refused | at most 6 |

What this means for operators: a PR no longer needs a hand merge after its CI was cancelled and started again. Look for `AUTOFIX_CI_RUN_ADOPTED` in the review log to see when the rule applied.
