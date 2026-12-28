<!-- changelog: fixed -->
- **Review: an approved PR whose branch was updated from the base no longer gets a "needs human intervention" comment.** Refs #12260, #12167.

  - When the review-blocked judge approves `merge_with_followup` but the base changed files the PR also changes, it updates the branch and writes `judge_skip_reason=base_moved_overlap`. The "Post review-blocked comment on PR (autofix exhaustion)" step had no text for that reason and posted the autofix-cap comment with its `ai:autofix-cap-head:v1` marker.
  - It now posts "AI review/autofix — merge deferred: branch updated from the base": the PR merges after CI passes on the new head, this is not autofix exhaustion and no action is required. The "What to do" list and the cap-head marker are left out for this reason only.
  - Every other reason posts the same bytes as before. Labels, alerts, retry counts and merge decisions are unchanged.
  - A new contract test fails when `scripts/review_rb_judge.sh` writes a fixed `judge_skip_reason` value that has no comment case and no listed reason why the default text fits. It also reads the fixed values the judge writes through a variable (`fix_no_changes*` and the red-check values `final_ci_repair_requested`, `final_ci_handover`, `final_ci_handover_posted`, `base_synced`), and checks that the red-check values stay in the step's `fromJSON` exclusion list.
  - Possible wording gaps, left on the default autofix-cap text in this change (no new text added): `fix_failed`, `fix_transfer_failed` and `security_followup_guard`.

What this means for consumer repos: nothing to do; the comment step runs through the reusable `review_autofix.yml`, so consumers get the new text automatically.
