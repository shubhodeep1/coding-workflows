<!-- changelog: changed -->
- **The live-copy hold release writing no skip entry is now a recorded decision, covered by merge-train tick tests.** Refs #10888, Refs #10901 (issue #11097).

  - When the `.claude` live-copy hold makes a merge-lease holder wait, `_merge_lease_release_hold_holder` (`scripts/pr_checks_lib.sh`) frees its slot and writes no `revoked_claude_live_copy_hold` / `revoked_claude_live_copy_unknown` skip entry. This supersedes AD-1 (issue step 2) of #10888, which asked for those entries.
  - Why: in `_mt_merge_lease_tick` (`scripts/review_merge_train.sh`) a hard skip entry passes the still-labelled head over as `skip_head_unchanged` before the apply-mode `_merge_lease_pr_eligible` re-check runs, and a soft entry clears only on a confirmed head-gate success, so a `judge_decision` waiter would stay parked. With no entry, the tick reaches the PR as an ordinary waiter and the apply-mode eligibility check re-runs the hold on each tick that still sees the PR as a labelled waiter. A confirmed or unknown hold then removes `ai:merge-lease-wait` and hands the PR to the sweep.
  - New tests in `tests/test_review_merge_train.py` (`test_tick_reaches_a_waiter_released_by_the_live_copy_hold` and its `_end_to_end` variant) run the tick on the record the release leaves (`state=released`, or a multi-holder record without the PR's row) and check that a normal and a `judge_decision` waiter are both reached in apply mode, granted when the hold clears and handed to the sweep when it does not, and never skipped as `skip_head_unchanged`.
  - No behaviour change.

What this means for consumer repos: nothing changes.
