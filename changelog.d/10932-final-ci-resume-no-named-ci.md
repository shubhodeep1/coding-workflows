<!-- changelog: fixed -->
- **PRs in repos without a named CI check no longer sit in `ai:final-ci-merge-pending` forever.** The merge-train tick now hands them back to the review path.

When the review's merge wait times out on a slow CI run, the head is marked `ai:final-ci-merge-pending`. The poller's final-CI merge resume (`scripts/review_merge_train.sh`, `_mt_final_ci_merge_resume`) then resumes the merge only once a named required CI check is green. A repo with no named CI check never reaches that state, so the PR waited with `FINAL_CI_MERGE_RESUME ... outcome=waiting reason=no_named_ci_success ci_check=none` on every tick. fun-token-multi-chain PR #1029 waited from 02:51 to past 08:48 on 2026-12-08, holding up two issues that depend on it. The tick now drops the label with `outcome=dropped reason=no_named_ci_configured`, and the review path takes the PR back. It still never merges such a PR itself.

What this means for consumer repos without a named CI check: an approved PR whose checks wait timed out returns to review on the next poller tick instead of waiting until someone notices.
