<!-- agents: section="Workflow architecture" -->
Plan autopilot stale checkout and conflicting maintenance PR (#12704):
`run_gate` (`scripts/plan_autopilot.py`) reads the default branch's tip
(`GET git/ref/heads/<default>`, one call, only right before it would proceed)
and skips with `reason=stale_checkout` and `save_marker=false` when the
checked-out commit is not that tip, so a poll run that waited in the
`plan-autopilot-<repo>` concurrency group never audits an outdated commit; the
next poll run audits the new commit. A failed tip read, or an unreadable
checkout HEAD, is the existing `read_failed`. `run_apply` reads the tip again
before it writes anything (also for a no-change audit); when it moved and the
three-dot compare from the audited SHA lists a file (or `previous_filename`)
under `docs/plans/` or `docs/completed/`, or `docs/scripts-pending-removal.md`,
or the compare status is not `ahead`, or the file list is missing or may be
truncated (`COMPARE_FILES_CAP`), apply returns `dropped=default_branch_moved`
and exits 0: no push, no pull request, no status-issue create, `decisions`
writes nothing, `dispatch` returns `skip_reason=default_branch_moved`, and
report logs `PLAN_AUTOPILOT outcome=skip reason=default_branch_moved` without
saving the marker or recording `last_audit_sha`. When only other files
changed, apply goes on as before.
The oldest open maintenance PR is closed (PATCH `state=closed` plus a comment
naming the reason; the branch is kept) only when its author is the pipeline
login (`GET user`), `GET pulls/{n}` gave `mergeable=false` on two gate runs at
least `MAINTENANCE_CONFLICT_MIN_SECONDS` (15 minutes) apart on the same head
SHA, every commit's author and committer is the pipeline login or
`github-actions[bot]` with one of the `MAINTENANCE_COMMIT_SUBJECTS` first
lines, or is a review autofix commit (GitHub author and committer null,
both git emails in `PIPELINE_FIX_COMMIT_EMAILS`, the `.invalid` claude-bot and
codex-bot addresses, and the whole first line `PIPELINE_FIX_COMMIT_SUBJECT`
`[ai-autofix] apply PR fixes` or the conflict resolver's
`PIPELINE_RESOLVE_COMMIT_SUBJECT` `[ai-merge-resolve] resolve merge conflicts`;
`Apply the review fix to <path> (PR #<n>)` is a
command a person runs by hand and never counts), and no `type=User` account
left a review comment. A review comment by the pipeline login counts as a
person's too (it can be a person's account), unless it starts with the
pipeline's thread-resolution marker `PIPELINE_REVIEW_REPLY_MARKER`
(`<!-- ai-autofix-review-resolution:`). GitHub's update-branch merge from
the review pipeline's base sync (`PUT pulls/{n}/update-branch` in
`scripts/pr_checks_lib.sh`) also counts as the pipeline's: verified, two
parents, committer `UPDATE_BRANCH_COMMITTER_LOGIN` (`web-flow`), author the
pipeline login, first line exactly `Merge branch '<default>' into <head ref>`;
the same merge by any other author never counts. The closed PR is
removed from the gate's `open_prs`; a stored record with no maintenance PR
open is removed. `run_apply` reads the tip a second time right before the
push and drops the result the same way. The first observation is kept in the status issue's state marker as
`maintenance_pr_conflict = {pr, head_sha, first_seen_at}` (validated on read;
the gate result carries the key, `None` removes it). While it waits the gate
skips `maintenance_pr_open` with `save_marker=false` so the next tick looks
again; `mergeable=null` is no observation (marker unsaved, record unchanged);
`mergeable=true`, another author, a foreign commit or a person's review comment
waits with `save_marker=true` and clears the record. After a close the gate
goes on to its remaining checks. Any failed read or close closes nothing and
gives `read_failed`. Existing reasons keep their names. Tests:
`tests/test_plan_autopilot.py::test_gate_skips_stale_checkout_without_marker`,
`test_gate_tip_read_failure_is_read_failed`,
`test_apply_drops_audit_when_plans_changed_on_default_branch`,
`test_apply_goes_on_when_only_code_changed_on_default_branch`,
`test_gate_closes_own_conflicting_maintenance_pr_after_two_observations`,
`test_gate_never_closes_conflicting_pr_with_foreign_commit`,
`test_gate_mergeable_null_is_no_observation`.
