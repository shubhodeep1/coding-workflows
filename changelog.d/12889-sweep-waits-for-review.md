<!-- changelog: fixed -->
- **The review sweep no longer starts a full test run on a pull request whose review is still repairing it.**

When the short final test run ("delta") of a pull request failed twice, the pipeline sent it back to review and said that no full run would start, because it would fail the same way. The next `Internal: AI Review Autofix Sweep` tick then started that full run anyway, on a commit the running review was about to replace (pull request #12889, 2 January 2027). `scripts/review_final_ci_sweep.sh` now waits while a review or autofix run of the pull request is in flight, and logs `REVIEW_FINAL_CI ... outcome=deferred reason=delta_failed_review_in_flight`. If the review ends without changing the code, the full run still starts.

What this means for operators: fewer wasted test runs on the shared runners. No setting changes.
