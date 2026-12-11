<!-- changelog: changed -->
- **A pull request's final CI now runs only the tests its changes affect.** The full suite runs on `main` every 6 hours and whenever the selection cannot be trusted.

Every new PR head used to get the full `CI` suite, 46 to 48 jobs and about 9 runner-hours, and on 2026-12-02 those runs took 31 of 39 running jobs. Final CI is now dispatched with `pr_delta=true`. `tests-main-delta` diffs the PR's merge ref against its base parent and runs the selected tests and the CI-structure tests, using the same selector as `main`'s push CI. The seven full-suite jobs run in the same run when the selection cannot be trusted: selector error, too many tests, a sharded test, a timeout, or a merge ref that does not carry the head being certified. A failed delta run is answered with a full run before the PR goes back to review. `ci/final` says "(delta suite)" or "(full suite)".

| The numbers that matter | Value |
| --- | --- |
| Switch | `FINAL_CI_DELTA_ENABLED`; empty means on in coding-workflows, off elsewhere |
| Run title | `CI [pr:<n>] [delta]` |
| Full suite on `main` | every 6 hours (`ci.yml` schedule), unchanged |
| A full-suite failure on `main` | heal issue as today, no revert (owner decision Q169 A) |

What this means for operators: a PR merges after a delta run of its own changes, and a test that the selector missed shows up in `main`'s next scheduled run. Set the repository variable `FINAL_CI_DELTA_ENABLED=false` to go back to the full suite on every head. Consumer repositories keep the full suite unless they set the variable to `true` after their `ci.yml` has the `pr_delta` input.

### For contributors

The delta path reuses `tests-main-delta`, its shards and `lint`'s delta acceptance; `scripts/ci_main_delta.sh select` gained a PR mode (`CI_MAIN_DELTA_PR_MODE`). The final-CI decision treats ` [delta]` like ` [sync-quick]`. Tests are in `tests/test_ci_main_delta.py` and `tests/test_review_final_ci.py`.
