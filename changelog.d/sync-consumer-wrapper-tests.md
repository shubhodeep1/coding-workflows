<!-- changelog: added -->
- **The wrapper sync runs the consumer's own wrapper tests before auto-merge.** Refs #12085 (issue #12089).

  - In `update_workflows.yml`, the `commit_push` step of `update-wrappers` calls the new `scripts/sync_consumer_wrapper_tests.sh` after the sync commit exists. It runs the top-level `tests/test_*.py` files that name a changed wrapper file, on the sync commit and (only when they fail) on the base commit, in a Docker container with no network, no capabilities, a read-only root and no token or secret in its environment. Only `git archive` exports of the two commits are mounted.
  - A test that newly fails (it did not fail on the base) leaves the sync PR open: the `ai-sync/stable` path does not turn on auto-merge (`sync_pr_state=held_wrapper_tests`), and the `verify` job keeps its success status but does not turn on auto-merge (`auto_merge=held_wrapper_tests`). The new step "Report consumer wrapper test failures" posts one PR comment naming the tests and sends one WARNING alert per head commit.
  - The check fails open: no matching test file, no Docker, no `python3`, an image build failure, a timeout or an unusable result logs `SYNC_CONSUMER_WRAPPER_TESTS ... outcome=skipped reason=<token>` and the sync continues as before. Direct-push mode (`update_via_pull_request: false` with `UPDATER_PR_DELIVERY_ENABLED=false`) does not run the tests.
  - The `update-wrappers` job timeout rises from 40 to 52 minutes.

What this means for consumer repos: nothing to do. A sync whose wrapper changes break one of your tests named after a wrapper now stays open with a comment instead of merging; update the tests on your default branch, then rerun the updater or merge the PR by hand.
