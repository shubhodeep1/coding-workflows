<!-- changelog: changed -->
- **A pull request is no longer sent back to review for a test that is already failing on its base branch.** Its final CI result is marked as inherited, and the pull request is re-tested once the base is green.

On 2026-12-01 at 23:54 UTC one polluted test turned `CI` on `main` red. Every pull request whose final CI ran after that failed on the same test, was sent to review for a "repair" it could not make, got a new head, and queued another full CI run of 46 to 48 jobs. Now `scripts/review_final_ci_failed.sh` compares a failed final CI run with the base branch's newest finished push or scheduled run. When that run is red and every failing test of the pull request's run fails there too, in the same job (any shard of it) and step, the script posts an `ai:final-ci-inherited:v1` comment and dispatches no review. The review sweep waits while the base is red and updates the branch once it is green, which gives the new head its own final CI run.

| The numbers that matter | Value |
| --- | --- |
| Switch | `FINAL_CI_INHERITED_FAILURE_ENABLED`, default `true` |
| Failed jobs compared per run | 1 to 4 |
| Extra API reads on a failed final CI run | at most 11 (1 listing, 2 job lists, up to 8 logs) |
| Classifier time limit | 100 seconds |
| Review rounds and full CI runs started for an inherited failure | 0 |

What this means for operators: while `main` is red, pull requests wait instead of cycling through review. The log line is `REVIEW_FINAL_CI_FAILED ... outcome=inherited_deferred reason=base_red base_run=<id> tests=<n>`, and a waiting head shows `REVIEW_FINAL_CI_BASE_SYNC ... reason=base_red ... inherited=waiting` in the review sweep. Any doubt (an unreadable log, a cancelled job, one failing test the base run does not name) keeps the old hand-back. This applies in coding-workflows only, where the sweep's base sync runs.

### For contributors

The comparison is `classify-inherited` in `scripts/ci_cancelled_rerun.py`; it reuses `extract_failing_tests` from `scripts/workflow_failure_heal.py`. A head the sweep cannot sync (sync cap reached, update refused, or up to date with a green base) is handed back to review, so no head is stranded. Tests are in `tests/test_review_final_ci.py`.
