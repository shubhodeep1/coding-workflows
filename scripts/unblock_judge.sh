#!/usr/bin/env bash
# Signed job-token comments (run-volume plan item 15): route this script's
# gh comment calls through the shim even when no earlier step loaded it.
[ -z "${BASH_SOURCE[0]:-}" ] || AI_COMMENT_SIG_ACTIVATE_ONLY=1 source "$(dirname "${BASH_SOURCE[0]}")/gh_helpers.sh" >/dev/null 2>&1 || true
# Unblock judge (docs/plans/replace-claude-sessions-with-cli-engine-plan.md
# Phase 7, Q10-Q13).
#
# One run judges one blocked item: an issue, a pull request or an orchestrator
# project (its tracking issue). The poller's unblock scan dispatches it through
# unblock_judge_dispatch.yml. The run:
#   1. reads the item, its comments and, for a project item, the tracking
#      issue's comments, and works out the stop id (scripts/unblock_ledger.py);
#   2. if an earlier `descope` / `operator_step` verdict is waiting on its
#      fix-up issue, checks the fix-up instead: still open, it refreshes the
#      wait marker and stops; merged, it posts the stop's resume command
#      (scripts/unblock_actions.py followup) and stops, unless the protected
#      handoff applies and the verdict followed an automation-path rejection
#      that is still the newest guard result (#7287): then it records the
#      operator handoff (unblock_actions.py followup-handoff) instead;
#   2a. for a scope-blocked issue whose newest rejection is from the
#      automation-path guard, re-runs today's guard on the rejected paths and,
#      when it grants them all, resumes the issue without a verdict (once per
#      rejection run); a blocked fix-up the judge filed itself is listed once
#      in the `ai:operator-step` issue instead of getting another fix-up;
#   2a'. for an ai:check-triage issue, runs scripts/check_triage_resolution.py
#      gate (Q129): a verified fix closes the issue with evidence, no round;
#   2b. if a `wait` verdict (or an operator step, Q126) holds the item, checks
#      its condition instead (unblock_hold_condition): met, it posts the
#      stop's resume command (unblock_actions.py hold-followup); unmet, it
#      refreshes the hold and stops; after UNBLOCK_JUDGE_WAIT_MAX_DAYS, or
#      when the condition can no longer be met, the hold expires and the
#      item is judged again. A hold is not a round. A `workflow_run` hold
#      (#11231) is met once a run of <file> on <branch> that started after
#      the hold marker completes (one cached runs read per file, branch and
#      hold time). A `pr_mergeable` hold (#11273) is met once pull request
#      <pr> is merged, or open with `mergeable == true` and `mergeable_state`
#      not `dirty` (one pull request read per run; a met one closes the hold
#      and the integration-cap route reads the PR once more to decide again);
#   3. fingerprints the failure, asks the ledger what is still allowed
#      (never repeat a verdict per fingerprint, 2 rounds per item, 6 per
#      project, the terminal close), and, unless only the close is left, asks
#      the UNBLOCK_JUDGE role (prompts/mode-judge-unblock.txt) for a verdict;
#   4. validates the verdict against the ledger and the hard limits, posts it
#      with its <!-- ai:unblock:v1 ... --> marker on the item (and on the
#      tracking issue for a project's item), and runs the operations
#      scripts/unblock_actions.py plans for it.
#
# Usage: unblock_judge.sh            Env: REPOSITORY, ITEM.
# Optional env: SUPPORT_DIR (checkout with scripts/ and prompts/, default this
# script's repository root), TARGET_DIR (read-only checkout of the default
# branch for the model; default SUPPORT_DIR), RUNTIME_DIR,
# UNBLOCK_JUDGE_ENABLED (default true), NEEDS_HUMAN_DIGEST_ENABLED (default
# true: a ledger-forced terminal parks the item in the needs-human digest,
# scripts/operator_step_issue.py, instead of closing it; false restores the
# terminal close), UNBLOCK_JUDGE_MODEL,
# UNBLOCK_JUDGE_REASONING, UNBLOCK_JUDGE_TIMEOUT_SECS (default 1500),
# UNBLOCK_JUDGE_FIXUP_WAIT_HOURS (default 72),
# UNBLOCK_PROTECTED_HANDOFF_ENABLED (default false; #7060: on an issue whose
# newest trusted guard comment is an automation-path grant rejection,
# `descope` / `operator_step` record an operator handoff instead of a fix-up,
# and a trusted handoff hold marker keeps later runs from judging it again),
# UNBLOCK_JUDGE_WAIT_ENABLED (default true; `false` takes `wait` off the menu,
# ends open holds and lets an operator_step fix-up resume at once again; any
# other value is treated as false), UNBLOCK_JUDGE_WAIT_MAX_DAYS (default 14),
# UNBLOCK_INSTRUCTION_SANDBOX_CHECK_ENABLED (default true; any value other than
# `false` keeps it on: verdict instructions that need network or remote access
# are refused and the model is asked once more, op=instruction_sandbox_check),
# UNBLOCK_PR_HEAD_CAP_CHECK_ENABLED (default true; only `false` turns it off,
# issue #10754: for a PR item whose current head carries a trusted
# non-retryable review failure-cap marker, `retry_budget` is refused with
# head_capped_non_retryable:<reason> and the model is asked once more,
# op=head_cap_check; with the sandbox check on, a PR retry_budget whose
# instructions name a path the review editor never admits is refused with
# review_editor_path_excluded:<path>; reads only the comments already fetched),
# MOCK_UNBLOCK_JUDGE_JSON (tests only: used instead of the model),
# MOCK_UNBLOCK_JUDGE_JSON_REASK (tests only, default empty: the model's answer
# to the sandbox re-ask when set),
# MOCK_UNBLOCK_JUDGE_NOW (tests only).
# UNBLOCK_JUDGE_TARGET_REPO_GUARD_ENABLED (default true; read by
# scripts/unblock_actions.py: a harness-owned verdict files a heal report
# instead of a fix-up; `false` restores the old behaviour),
# WORKFLOW_HEAL_ENABLED (default true; `false` skips the heal report and the
# project hold request).
# UNBLOCK_EXISTING_PR_ROUTING_ENABLED (default true; #9809): for an issue at
# needs-human, blocked, a guard stop or implement-diagnose-failed that already
# has an open implementation PR (unblock_resolve_implementation_pr), the reset
# posts the judge's note on that PR, dispatches its review and clears the stop
# label instead of posting `/approved`, which implement.yml refuses with
# `existing_pr`; `false` keeps today's reset; any other value is treated as
# false and logged. Also read by scripts/unblock_actions.py.
# UNBLOCK_REISSUE_OWN_PR_GUARD_ENABLED (default true; #10241; only `false`
# turns it off, any other value keeps the guard): for an issue item one GraphQL
# read (shared with the #9809 lookup, unblock_resolve_own_prs) lists its own
# open `ai/issue-<n>` PRs by the pipeline login into context.json `own_prs`
# and the judge context `own_pull_requests`. A standalone issue's `reissue`
# is refused while one has a pipeline `ai-review/head-gate` success, carries
# the merge-lease wait label, or the read failed: one comment ending in
# `<!-- ai:unblock-wait:v1 item=<n> reason=<reason> pr=<m|unknown> -->`, no
# round marker, nothing created or closed. A re-issue that goes ahead
# comments "Superseded by #<new>" on each other own PR and closes it.
# Log keys: UNBLOCK_JUDGE item=<n> op=own_prs outcome=ok|unknown count=<k> reason=<token>,
# UNBLOCK_JUDGE item=<n> op=reissue outcome=refused reason=own_pr_green|own_pr_lease_wait|own_pr_unknown pr=<m|unknown>,
# UNBLOCK_JUDGE item=<n> op=reissue outcome=own_pr_closed pr=<m> new=<k>,
# UNBLOCK_OWN_PR_HOLD_HANDBACK_ENABLED (default true; #11787; only `false`, any
# case, turns it off; read from the script environment only): an unmet
# `pr_on_branch` hold of an issue at `needs-human` (with `ai:done`) that waits
# on the issue's own approved, green implementation PR (context.json
# `own_prs`, the hold check's PR read) removes `ai:needs-human` and closes the
# hold as `expired`, so the normal merge path owns the PR; it never merges
# the PR itself (unblock_actions.py own-pr-hold-handback; no extra API call).
# The PR read must show the same head as `own_prs`, no `[skip ai]` title and
# no MERGE_LEASE_HOLD_LABELS label (the merge path would refuse it). The
# workflow forwards that repository variable (#11861); when it is absent
# from the environment (for example a direct run) only the default list is
# known, so any PR label outside the `ai:` namespace keeps the hold (reason
# hold_labels_unknown), as
# does a mergeable state of `unknown` (reason not_mergeable). It needs
# UNBLOCK_REISSUE_OWN_PR_GUARD_ENABLED on: with that switch `false`,
# unblock_resolve_own_prs writes no `own_prs` and the hold is always kept
# (reason own_prs_unavailable).
# Log keys: UNBLOCK_JUDGE item=<n> kind=<k> stop=<s> op=hold hold=pr_on_branch ref=<r> outcome=handed_back reason=own_pr_green pr=<m>,
# UNBLOCK_JUDGE item=<n> op=hold hold=pr_on_branch ref=<r> outcome=skip reason=label_failed,
# UNBLOCK_FOLLOWUP_DEDUPE_ENABLED (default true; #11990; only `false`, any
# case, turns it off; read from the script environment only): an
# `accept_with_followup` create_issue op carries `followup_item` (the judged
# item). Before creating, one paginated listing of the open issues the
# pipeline login created looks for an earlier follow-up of the same item: a
# body line `<!-- ai:unblock-followup:v1 item=<n> -->`, or (legacy, filed
# before #11990) a first line exactly `Accepted with this follow-up by the
# unblock judge (#<n>).`. Pull requests and other authors never match. On a
# match the new instructions are commented on the oldest one and nothing is
# created; a failed comment fails the ops (no create, no reset). A failed
# listing (more than 2000 records, or an unknown pipeline login) falls back to
# creating the issue (fail open).
# Issue #12673: for a pull request item (ITEM_KIND=pr) with no such
# follow-up, the same listing also matches the review loop's open
# review-findings follow-up of the PR (review_apply_fixes.sh: title exactly
# `Review findings the autofix editor cannot reach - PR #<n>` and a body line
# exactly `<!-- AI_REVIEW_UNREACHABLE_FOLLOWUP pr=<n> -->`), unless a body
# line routes it `pr_branch` (`<!-- AI_REVIEW_UNREACHABLE_ROUTE pr=<n>
# route=pr_branch ...`, a must-fix blocker, #12533). An unblock follow-up wins
# over a findings issue; the instructions are commented on the newest match
# (the one the review loop keeps appending to) and nothing is created. Issue
# items never take this match, nor does a follow-up whose op body carries an
# `Integration branch:` line (#11795: branch readers read the issue body only).
# Log keys: UNBLOCK_JUDGE item=<n> op=create_issue outcome=deduped|dedupe_comment_failed existing=<m>,
# UNBLOCK_JUDGE item=<n> op=create_issue outcome=followup_merged_into_existing existing=<m>,
# UNBLOCK_JUDGE item=<n> op=create_issue outcome=dedupe_comment_failed existing=<m> match=review_findings,
# UNBLOCK_JUDGE item=<n> op=followup_lookup outcome=none|failed|truncated [reason=login_unknown],
# UNBLOCK_JUDGE item=<n> op=followup_lookup outcome=review_findings_skipped existing=<m> reason=integration_branch,
# UNBLOCK_FIXUP_HEAD_ROUTING_ENABLED (default true; #10383; `false` off, any
# other value off with a warning; also read by scripts/unblock_actions.py):
# a standalone trusted PR's `descope` / `operator_step` fix-up carries
# `- Integration branch: <head>` for any open same-repository head except the
# default branch, `stable`, `promote-candidate`, `orchestrator/project-<n>`
# and a protected branch (one `repos/<repo>/branches/<head>` read). A refused
# head files no fix-up: with the needs-human digest on, the verdict is recorded
# as a `close` (terminal_reason fixup_head_unroutable) and the PR is parked.
# UNBLOCK_FIXUP_UNVERIFIED_HEAD_PARK_ENABLED (default true; #11921; read only by
# scripts/unblock_actions.py): without the PR's state / default-branch facts a
# head that is not `ai/issue-<n>` is refused the same way
# (`op=fixup_route outcome=refused reason=head_unverified_unroutable action=park`);
# `false` files today's line-less fix-up on the default branch.
# A hold `item_closed` on this item's own fix-up that is open, `ai:blocked`
# and carries the pipeline's `ai:unblock-fixup-escalated:v1` marker ends in a
# host-forced terminal close (`decide --host-terminal fixup_escalated`), so
# the item is parked instead of waiting forever. `false` restores the
# `ai/issue-<n>`-only line, no refusal and the plain hold.
# Log keys: UNBLOCK_JUDGE item=<n> op=fixup_route outcome=head|refused|legacy|none|skip reason=<token> [action=park|fixup] head=<ref>
# (`action=` only on outcome=refused: `park` records the parking close, `fixup` files the fix-up with the digest off),
# UNBLOCK_JUDGE item=<n> op=hold hold=item_closed ref=<f> outcome=fixup_escalated,
# UNBLOCK_JUDGE item=<n> op=comment issue=<m> outcome=skip reason=no_created_issue.
# UNBLOCK_CREATED_ISSUES_FILE (optional, default unset): unblock_run_ops
# appends each issue number it creates to this file.
# UNBLOCK_NOTHING_TO_IMPLEMENT_CLOSE_ENABLED (default true; #8470): once a
# fix-up is done, a standalone issue whose planning stop was "nothing to
# implement" is closed as completed instead of resumed; `false` resumes it.
# It also covers a standalone issue with no pending fix-up wait (#9946: no
# wait at all, or the wait ended before the block); `false` turns both paths
# off.
# It also turns off the verified close below.
# PLAN_NOTHING_TO_IMPLEMENT_VERIFY_ENABLED (default true; #10062, Phase 8b):
# a standalone issue whose newest trusted "Planning blocked" comment gives the
# nothing-to-implement reason, and which carries a trusted
# `ai:implement-success-noop:v1 issue=<n>` marker from that plan run's verify
# (scripts/plan_nothing_to_implement_verify.sh passed the listed tests but
# could not close the issue), is closed as completed without a fix-up (no new
# reads; at most three writes, as the fix-up close). Parsed like that script:
# unset, empty, 1, true, yes or on (any case) is on; anything else restores
# today's flow. Forwarded by unblock_judge.yml.
# UNBLOCK_ORCHESTRATOR_NOTHING_TO_IMPLEMENT_CLOSE_ENABLED (default true; #9808):
# an orchestrator-managed issue (tracking issue set) whose planning stop was
# "nothing to implement" is closed as completed with `ai:closed` too, after a
# done fix-up or on the main path without one, so the poller counts it done;
# unset, empty or `true` (any case) keeps it on, `false` resumes it, and any
# other value resumes it with a warning. Read from the script's environment
# only; unblock_judge.yml does not forward it.
# UNBLOCK_FIXUP_DELIVERED_CLOSE_ENABLED (default true; #8530): once a fix-up
# merged into the default branch and changed every file a standalone
# pipeline-authored ai:workflow-heal issue lists under `## Affected files`,
# while the issue's `Target branch:` is another branch, the issue is closed as
# completed instead of resumed; `false` resumes it. Read from the script's
# environment only; unblock_judge.yml does not forward it.
# UNBLOCK_HOLD_DELIVERED_CLOSE_ENABLED (default true; #10881): the judge
# context lists the pull requests on a standalone issue's timeline with their
# merge facts (`cross_referenced_prs`, from the existing timeline GraphQL
# read), and a `wait` on `pr_on_branch` may carry `delivers: true` for one of
# them (the hold marker then carries ` delivers=true`). Once that hold is met,
# on a later run or checked once on the run that posted it, a standalone
# issue whose pull request merged into the default branch is closed as
# completed with `ai:closed` instead of resumed. Only `false` (any case)
# restores today's resume and a byte-identical judge context. Forwarded by
# unblock_judge.yml.
# UNBLOCK_JUDGE_CANCELLED_ENABLED (default true; #11082; only `false` turns it
# off): an issue that is not an ai:security finding and not under a no-waiver
# stop may get the `cancelled` verdict, for work its owner cancelled. The
# verdict cites a plan line (a `Path:` of the trusted tracking issue at its
# `Branch:`, or that path on the default branch; a tracking issue naming no
# plan allows none) naming the item or its phase with only status words
# before the cancel word, or a trusted owner/collaborator comment on the item
# naming it (`#<n>`, its phase or `this issue`) the same way; the judge
# re-reads and re-checks it (unblock_ledger.py
# cancel-target / cancel-evidence) before it closes the item and its open
# unblock fix-ups `not_planned`. Evidence that does not verify is a refused
# answer (counted invalid_verdict wait marker, never a fallback verdict); a
# failed read posts the uncounted marker. Read from the script's environment
# only; unblock_judge.yml does not forward it, so a repository variable has
# no effect yet. Logs:
# UNBLOCK_JUDGE_CANCELLED item=<n> evidence=<plan|comment> outcome=closed fixups=<k>,
# UNBLOCK_JUDGE_CANCELLED item=<n> evidence=<plan|comment> outcome=failed reason=actuation_failed,
# UNBLOCK_JUDGE_CANCELLED item=<n> evidence=<plan|comment|none> outcome=wait reason=cancel_evidence_missing detail=<token>.
#
# Both engines run in a network-isolated container with a host-side provider relay;
# its output is data, and verdicts containing literal or encoded credentials
# are rejected before only ledger-approved operations are acted on.
# A PR binds to a project only with a same-repository head, an ai/issue-<n>
# head branch, and <n> in pipeline-authored project state.
#
# Never fails its caller: every problem is logged and the exit code is 0.
# API budget (CLAUDE.md §15), per run: one `user` read, the item, its
# comments (paginated; fresh reads before recording a `project-failed`
# verdict and before its terminal label), the tracking issue's comments for a project's item,
# at most one linked-issue read, one fix-up read while waiting (plus one
# paginated fix-up comments read when the fix-up closed `completed` with
# `ai:closed` and without `ai:merged`, #8191), the PR diff,
# at most three run-metadata reads to bind a run cited in a pipeline-authored
# comment to this item, then that run's log, one verdict comment (two for a
# project's item) and
# the planned operations (at most about six writes; #11958: a `reissue` or
# `close` of a trusted PR bound to its `ai/issue-<n>` issue adds one GraphQL
# read and at most two writes, a comment and the issue close). For a standalone `reissue`
# of a CI-failure issue (#7032, unblock_resolve_ci_owner): one owning-PR read,
# then either one `actions/runs?head_sha=` read plus the shared check gate
# (one protection read plus paginated check-runs) or one `git/ref` read. A scope re-grant also
# reads the source issues a pipeline-authored item names (files_touched_scope_guard.py
# --origin-repo: at most 8 issues, two attempts each). A failed project marker
# is reconciled if the item stays blocked; actuation used the item ledger.
# A hold check reads at most two items (the pull request and its compare
# against the branch, or the issue) or runs a local `git grep` in TARGET_DIR.
# #10881: a met `pr_on_branch` hold marked ` delivers=true` reads nothing more
# (the pull request read gives its merge facts) and closes a standalone issue
# with three writes (comment, label, close) plus the hold comment update; a
# new `delivers` hold is checked once on the run that posts it (the same two
# reads). The cross-referenced pull requests reuse the timeline GraphQL read.
# Phase 6 (R4a, #9967): a `pr_on_branch` hold whose merged PR is `ahead` of or
# `diverged` from the branch also makes two git fetches (the branch at depth
# 300, the merge commit at depth 2) into a scratch bare repository,
# RUNTIME_DIR/hold-git, with GH_TOKEN in GIT_CONFIG_* env only, then counts as
# met when `git cherry` shows the squash commit patch-equivalent on the branch
# (UNBLOCK_HOLD_PATCH_EQUIVALENCE_ENABLED, default true; `false` restores
# unmet). An unmet `placeholder_retired` hold on a standalone ai:workflow-heal
# issue reads at most one fallback run, one workflow runs page (or the `#<n>`
# source item's state) and one open-PR listing, then closes the issue as
# completed when workflow_failure_heal.py heal-stale-decision --purpose
# unblock_placeholder says the failure did not come back
# (UNBLOCK_PLACEHOLDER_RECURRENCE_CHECK_ENABLED, default true; `false`
# restores unmet; thresholds HEAL_STALE_GREEN_RUNS default 5,
# HEAL_STALE_MIN_AGE_HOURS default 24). MOCK_UNBLOCK_HOLD_GIT_REMOTE (tests
# only, default unset) replaces the fetch remote.
# For an ai:workflow-heal issue (Q148, unblock_heal_already_fixed): the
# repository's heal issues (paginated), one re-issue search, and at most three
# closed-PR reads for the fix branches of matching siblings.
# For an issue whose newest trusted wait is a pending heal release wait
# (#11007, unblock_heal_release_wait_skip): one paginated `issues/<n>/events`
# read, only when the marker is pending and ai:waiting-on-dependency is absent.
# A `heal_report` op (harness routing): one actions/runs listing and one
# repository_dispatch to shubhodeep1/coding-workflows; a `hold_request` op:
# one comment on the tracking issue. Plus, only when that listing yields no
# matching failed run, up to 5 single-run reads of run ids linked from the
# item's body and comments (#11642).
# CONSIST-001: the identity, item, item re-check, delivered-hold item re-check (#10881), item comments, cited-run
# chain-title (a trusted PR's `ai/issue-<n>` issue), fix-up head protection (#10383) and heal release wait events (#11007) reads,
# the watchdog-stall re-check's item and PR-head reads (#10796), and the cancel path's fix-up issue reads (#12591), go through gh_retry, so after a transient error (5xx, connection
# reset) one of them may be attempted up to GH_RETRY_MAX_ATTEMPTS times in
# total, with capped rate-limit waits. Permanent errors and every write still
# make one attempt.
# Log: UNBLOCK_JUDGE item= kind= stop= fingerprint= verdict= round= outcome= reason=
#      UNBLOCK_JUDGE item= op=hold hold= ref= outcome=held|holding|met|expired|skip reason=
#      UNBLOCK_JUDGE item= kind= stop= op=hold hold=pr_on_branch ref= outcome=met reason=patch_equivalent
#      UNBLOCK_JUDGE item= op=hold hold=pr_on_branch ref= outcome=closed reason=delivered
#      UNBLOCK_JUDGE item= op=hold hold=pr_on_branch ref= outcome=skip|warn reason=comment_failed|label_failed|close_failed|hold_refresh_failed
#      UNBLOCK_JUDGE item= kind= stop= op=hold_delivered ref= outcome=resume reason=disabled|not_applicable|facts_unavailable|not_merged|pr_not_on_default
#      UNBLOCK_JUDGE item= op=hold_delivered outcome=dropped reason=pr_not_cross_referenced|cross_ref_unavailable|disabled pr=
#      UNBLOCK_JUDGE item= op=hold hold=pr_on_branch ref= outcome=skip reason=block_state_changed_or_unavailable
#      UNBLOCK_JUDGE item= kind= stop= fingerprint= op=hold_delivered ref= outcome=skip reason=condition_already_met
#      UNBLOCK_JUDGE item= op=cross_ref_prs outcome=ok|unavailable count= reason=
#      UNBLOCK_JUDGE item= op=base_commits outcome=ok|unavailable commits= paths= reason=
#      UNBLOCK_JUDGE item= kind= stop= op=base_delivered outcome=offered|not_offered|parked|refused|held reason=
#      UNBLOCK_JUDGE item= kind= stop= op=hold hold=placeholder_retired ref= outcome=impossible reason=no_recurrence green_runs=
#      UNBLOCK_JUDGE item= kind= stop= op=hold hold=placeholder_retired ref= outcome=skip reason=close_failed|outcome=warn reason=comment_failed
#      UNBLOCK_JUDGE item= kind= stop= fixup= op=operator_step outcome=resumed_dark placeholder=
#      UNBLOCK_JUDGE item= kind= stop= op=hold hold=placeholder_retired ref= outcome=resumed_dark
#      UNBLOCK_JUDGE item= op=heal_report issue= label= runs_fallback=linked fetched= matched=
#      UNBLOCK_JUDGE item= op=operator_step_resume_config outcome=on reason=invalid_flag
# Phase 5a (#10658, UNBLOCK_OPERATOR_STEP_RESUME_ENABLED, default true; `false`
# restores the hold or escalation; any other value stays on with a warning): a
# merged `_UNSET_OPERATOR_STEP` fix-up resumes the item with that code off
# (one script-written comment naming the operator-step tracker, then the
# stop's resume command) instead of holding it on placeholder_retired. An
# open placeholder_retired hold whose done fix-up wait names the same
# placeholder makes one more fix-up read; when that fix-up merged, the hold
# ends met (outcome=resumed_dark) after the variable/secret and #9967
# recurrence checks.
#      UNBLOCK_JUDGE item= op=reissue outcome=superseded pr= head=
#      UNBLOCK_JUDGE item= kind= stop= fingerprint= op=instruction_sandbox_check outcome=reasked|refused_after_reask reason=
#      UNBLOCK_JUDGE item= kind=pr stop= op=head_cap_check outcome=capped|none|unavailable reason= non_retryable=
#      UNBLOCK_JUDGE item= kind= stop= fingerprint= op=head_cap_check outcome=reasked|refused_after_reask|held_on_capped_head reason=head_capped_non_retryable cap=
#      UNBLOCK_JUDGE item= kind= stop= fingerprint= op=instruction_sandbox_check outcome=reasked|refused_after_reask reason=review_editor_path_excluded path=
#      UNBLOCK_JUDGE item= op=ci_owner outcome= reason=|pr=
#      UNBLOCK_JUDGE item= op=heal_already_fixed outcome=closed|judge|skip sibling= pr= status=|reason=
#      UNBLOCK_JUDGE item= op=heal_release_wait outcome=skip reason=pending|events_unavailable phase=
#      UNBLOCK_JUDGE item= op=heal_release_wait outcome=judge reason=released|support_missing
#      UNBLOCK_JUDGE item= kind= stop= fixup= op=nothing_to_implement outcome=closed|skip reason=comment_failed|label_failed|close_failed
#        (fixup=none on the #9946 no-wait path)
#      UNBLOCK_JUDGE item= kind= stop= fixup=none op=nothing_to_implement outcome=skip reason=verify_failed
#        (#10728: failed/timeout Verify note on the no-wait path; UNBLOCK_NOTHING_TO_IMPLEMENT_FAILED_VERIFY_HOLD_ENABLED)
#      UNBLOCK_JUDGE item= kind= stop= fixup=none op=nothing_to_implement outcome=closed reason=verified_noop|outcome=skip reason=comment_failed|label_failed|close_failed
#      UNBLOCK_JUDGE item= kind= stop= fixup= tracking= op=nothing_to_implement_orchestrator outcome=closed|skip reason=comment_failed|label_failed|close_failed|invalid_flag
#      UNBLOCK_JUDGE item= kind= stop= fixup= op=fixup_delivered outcome=closed|resume|skip reason=|pr=
#      UNBLOCK_JUDGE item= kind= stop= fixup= op=fixup_delivered outcome=warn reason=wait_update_failed
#      UNBLOCK_JUDGE item= op=heal_report issue= label= outcome=sent|failed|skip reason=
#      UNBLOCK_JUDGE item= op=hold_request issue= outcome=posted|failed|skip reason=
#      UNBLOCK_JUDGE item= op=chain_title issue= outcome=unavailable reason=read_failed
#      UNBLOCK_TARGET_REPO_GUARD item= verdict= outcome=consumer|harness|mixed|disabled paths=
# Project-failed fallback skips: project_state_unverified, project_not_failed,
# project_state_recheck_unavailable, project_resumed.
set -uo pipefail

UNBLOCK_SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SUPPORT_DIR="${SUPPORT_DIR:-$(cd "${UNBLOCK_SELF_DIR}/.." && pwd)}"
TARGET_DIR="${TARGET_DIR:-${SUPPORT_DIR}}"
RUNTIME_DIR="${RUNTIME_DIR:-${RUNNER_TEMP:-/tmp}/unblock-judge}"
mkdir -p "${RUNTIME_DIR}"
UNBLOCK_SOURCE_REPO="shubhodeep1/coding-workflows"
NEEDS_HUMAN_DIGEST_ENABLED="${NEEDS_HUMAN_DIGEST_ENABLED:-true}"
# #10383: see the header; unblock_actions.py reads the same variable.
UNBLOCK_FIXUP_HEAD_ROUTING_ENABLED="${UNBLOCK_FIXUP_HEAD_ROUTING_ENABLED:-true}"
UNBLOCK_INSTRUCTION_SANDBOX_CHECK_ENABLED="${UNBLOCK_INSTRUCTION_SANDBOX_CHECK_ENABLED:-true}"
# Issue #10754: refuse a no-op retry_budget on a capped PR head (see above).
UNBLOCK_PR_HEAD_CAP_CHECK_ENABLED="${UNBLOCK_PR_HEAD_CAP_CHECK_ENABLED:-true}"
# Issue #11082: `cancelled` on the menu (see above); only `false` turns it off.
UNBLOCK_JUDGE_CANCELLED_ENABLED="${UNBLOCK_JUDGE_CANCELLED_ENABLED:-true}"
# Spliced into the re-ask prompt, so it is never taken from the environment.
UNBLOCK_JUDGE_REASK_NOTE=""
# Set by unblock_ask_model when the model gave no answer; never from the environment.
UNBLOCK_JUDGE_MODEL_NO_ANSWER="false"
if [ -f "${SUPPORT_DIR}/scripts/label_helpers.sh" ]; then
	# shellcheck source=/dev/null
	source "${SUPPORT_DIR}/scripts/label_helpers.sh"
fi
# CONSIST-001: retry transient GitHub errors (5xx, connection reset) on the
# judge's read-only GETs the same way the poller paths do. gh_retry wraps only
# the comments, identity, item-metadata, item re-check, delivered-hold item
# re-check (#10881), cited-run and
# chain-title (a trusted PR's `ai/issue-<n>` issue) and fix-up head
# protection (#10383, `repos/<repo>/branches/<head>`) and heal release wait
# events (#11007, `repos/<repo>/issues/<n>/events`) reads, plus the
# watchdog-stall re-check's item and PR-head reads (#10796) and the cancel
# path's fix-up issue reads (#12591);
# writes (comment POSTs, label POST/DELETE, PATCH, issue creation, dispatches)
# stay single-attempt on purpose. gh_helpers.sh has a load guard, so this is a
# no-op when label_helpers.sh already sourced it. A missing or unsourceable
# helper falls back to a pass-through, which runs each read exactly as before.
if [ -f "${SUPPORT_DIR}/scripts/gh_helpers.sh" ]; then
	# shellcheck source=/dev/null
	source "${SUPPORT_DIR}/scripts/gh_helpers.sh" >/dev/null 2>&1 || true
fi
type gh_retry >/dev/null 2>&1 || gh_retry() { "$@"; }

unblock_log()
{
	echo "UNBLOCK_JUDGE $*"
}

unblock_py()
{
	PYTHONDONTWRITEBYTECODE=1 python3 "$@"
}

unblock_now()
{
	if [ -n "${MOCK_UNBLOCK_JUDGE_NOW:-}" ]; then
		printf '%s\n' "${MOCK_UNBLOCK_JUDGE_NOW}"
	else
		date -u +%Y-%m-%dT%H:%M:%SZ
	fi
}

# All comments of an issue or PR, oldest first, as one JSON array.
unblock_fetch_comments()
{
	local number="$1" out="$2"
	if ! gh_retry gh api --paginate "repos/${REPOSITORY}/issues/${number}/comments?per_page=100" 2>/dev/null | jq -s 'add // []' > "${out}" 2>/dev/null; then
		echo '[]' > "${out}"
		return 1
	fi
	jq -e 'type == "array"' "${out}" >/dev/null 2>&1 || { echo '[]' > "${out}"; return 1; }
}

# Only the pipeline login's V2 state can authorize the unlabeled project-failed
# fallback. No V1 or untrusted-comment fallback is safe for this decision.
unblock_trusted_project_status()
{
	local comments_file="$1" out_state_file="$2"
	jq -e --arg login "${UNBLOCK_LOGIN}" '
		if type == "array" then [.[] | select(.user.login == $login)] else empty end
	' "${comments_file}" > "${RUNTIME_DIR}/project_state_comments.json" 2>/dev/null || return 1
	unblock_py "${SUPPORT_DIR}/scripts/orchestrate_state_v2.py" extract \
		--require-latest --comments-json "${RUNTIME_DIR}/project_state_comments.json" > "${out_state_file}" 2>/dev/null || return 1
	jq -er 'if type == "object" and (.status | type == "string") then .status else empty end' \
		"${out_state_file}" 2>/dev/null
}

unblock_tg()
{
	local level="$1" text="$2"
	if [ -f "${SUPPORT_DIR}/scripts/tg_helpers.sh" ]; then
		# shellcheck source=/dev/null
		source "${SUPPORT_DIR}/scripts/tg_helpers.sh" 2>/dev/null || true
		if declare -F tg_send_msg >/dev/null 2>&1; then
			tg_send_msg "${text}" "${level}" >/dev/null 2>&1 || true
		fi
	fi
}

# unblock_needs_human_alert ITEM PARKING TEXT — at most one persisted CRITICAL
# alert attempt per needs-human parking (stuck-states P6b, Refs #8291).
# Claim (a trusted ai:unblock-park-alert comment on the item, written before
# any Telegram call) -> send once -> confirm with the message id. Skips without
# a claim when Telegram cannot send at CRITICAL, so the attempt is not used up.
# Never retries a send and never fails the op list. Logs NEEDS_HUMAN_ALERT.
unblock_needs_human_alert()
{
	local item="$1" parking="$2" text="$3" claim_json="" claim_id="" msg_id=""
	if [ -f "${SUPPORT_DIR}/scripts/tg_helpers.sh" ]; then
		# shellcheck source=/dev/null
		source "${SUPPORT_DIR}/scripts/tg_helpers.sh" 2>/dev/null || true
	fi
	if ! declare -F tg_alert_configured >/dev/null 2>&1 || ! declare -F tg_send_msg >/dev/null 2>&1; then
		echo "NEEDS_HUMAN_ALERT item=${item} parking=${parking} outcome=skip reason=helper_missing" >&2
		return 0
	fi
	if ! tg_alert_configured CRITICAL; then
		echo "NEEDS_HUMAN_ALERT item=${item} parking=${parking} outcome=skip reason=telegram_unconfigured" >&2
		return 0
	fi
	if ! claim_json="$(unblock_py "${SUPPORT_DIR}/scripts/operator_step_issue.py" needs-human alert-claim \
		--repo "${REPOSITORY}" --item "${item}" --parking "${parking}" --trusted-login "${UNBLOCK_LOGIN}")"; then
		echo "NEEDS_HUMAN_ALERT item=${item} parking=${parking} outcome=failed reason=claim_failed" >&2
		return 0
	fi
	# Not claimed (already attempted, lost race, unverified, disabled): the
	# helper logged why; never send.
	jq -e '.claimed == true' <<< "${claim_json}" >/dev/null 2>&1 || return 0
	claim_id="$(jq -r '.comment_id // empty' <<< "${claim_json}" 2>/dev/null || true)"
	if ! [[ "${claim_id}" =~ ^[1-9][0-9]{0,19}$ ]]; then
		echo "NEEDS_HUMAN_ALERT item=${item} parking=${parking} outcome=failed reason=claim_id_missing" >&2
		return 0
	fi
	# stderr kept: tg_send_msg logs why a send returned no message id (curl stderr stays silenced inside).
	msg_id="$(tg_send_msg "${text}" CRITICAL || true)"
	if [[ "${msg_id}" =~ ^[1-9][0-9]{0,19}$ ]]; then
		if ! unblock_py "${SUPPORT_DIR}/scripts/operator_step_issue.py" needs-human alert-confirm \
			--repo "${REPOSITORY}" --item "${item}" --parking "${parking}" --comment-id "${claim_id}" \
			--message-id "${msg_id}" >/dev/null; then
			echo "NEEDS_HUMAN_ALERT item=${item} parking=${parking} outcome=failed reason=confirm_write_failed" >&2
		fi
	else
		# Explicit failure or ambiguous timeout: the claim stays state=attempted
		# and is never retried for this parking.
		echo "NEEDS_HUMAN_ALERT item=${item} parking=${parking} outcome=unconfirmed reason=send_failed_or_ambiguous" >&2
	fi
	return 0
}

# The newest trusted wait marker: `<comment id> <fixup> <done|open> <iso time>`.
unblock_latest_wait()
{
	jq -r --arg login "${UNBLOCK_LOGIN}" --arg item "${ITEM}" '
		[.[] | select((.user.login // "") == $login)
			| . as $c
			| ((.body // "") | split("\n") | map(select(test("\\S"))) | last // "" | rtrimstr("\r")) as $last
			| ($last | capture("^<!-- ai:unblock-wait:v1 item=(?<item>[0-9]+) fixup=(?<fixup>[0-9]+)(?<done> done)? -->$")?) as $m
			| select($m.item == $item)
			| {id: $c.id, fixup: $m.fixup, done: (if ($m.done // "") != "" then "done" else "open" end), at: ($c.created_at // ""), updated: ($c.updated_at // $c.created_at // "")}]
		| sort_by(.at) | last // empty
		| "\(.id) \(.fixup) \(.done) \(.at) \(.updated)"
	' "${RUNTIME_DIR}/item_comments.json" 2>/dev/null || true
}

# unblock_fixup_success_noop <fixup> — did the implement phase close this
# fix-up as already implemented? Looks for the success-no-op marker
# `<!-- ai:implement-success-noop:v1 issue=<fixup> -->` (implement.yml,
# Guard 0) as the last line of a comment by the pipeline login.
# Returns 0 when found, 1 when not, 2 when the comments cannot be read.
# API calls (§15): one paginated comments read, only for a fix-up that
# closed `completed` with `ai:closed` and without `ai:merged`.
unblock_fixup_success_noop()
{
	local fixup="$1" comments_file="${RUNTIME_DIR}/fixup_${1}_comments.json"
	if ! unblock_fetch_comments "${fixup}" "${comments_file}"; then
		return 2
	fi
	if jq -e --arg login "${UNBLOCK_LOGIN}" --arg fixup "${fixup}" '
		any(.[]; (.user.login // "") == $login
			and (((.body // "") | split("\n") | map(select(test("\\S"))) | last // "" | rtrimstr("\r"))
				== "<!-- ai:implement-success-noop:v1 issue=\($fixup) -->"))
	' "${comments_file}" >/dev/null 2>&1; then
		return 0
	fi
	return 1
}

# Default on: unset, empty or `true`; `false` turns waits off; any other
# value turns them off and says so.
unblock_wait_enabled()
{
	case "${UNBLOCK_JUDGE_WAIT_ENABLED:-true}" in
		""|true|TRUE|True) return 0 ;;
		false|FALSE|False) return 1 ;;
	esac
	unblock_log "item=${ITEM:-} op=wait_config outcome=disabled reason=invalid_value"
	return 1
}

# Phase 5a (#10658): default on: unset, empty or `true`; `false` turns the
# operator-step resume off (today's hold or escalation); any other value stays
# on and says so. Callers inside a stdout capture redirect it to stderr.
unblock_operator_step_resume_enabled()
{
	case "$(printf '%s' "${UNBLOCK_OPERATOR_STEP_RESUME_ENABLED:-true}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" in
		""|true) return 0 ;;
		false) return 1 ;;
	esac
	echo "::warning::UNBLOCK_OPERATOR_STEP_RESUME_ENABLED is not true or false; operator-step resume stays on" >&2
	unblock_log "item=${ITEM:-} op=operator_step_resume_config outcome=on reason=invalid_flag"
	return 0
}

unblock_wait_max_hours()
{
	local days="${UNBLOCK_JUDGE_WAIT_MAX_DAYS:-14}"
	if ! [[ "${days}" =~ ^[0-9]{1,3}$ ]] || [ "$((10#${days}))" -lt 1 ]; then
		# stderr: callers read the hours from stdout.
		unblock_log "item=${ITEM:-} op=wait_config outcome=default reason=invalid_max_days" >&2
		days=14
	fi
	echo "$((10#${days} * 24))"
}

# The newest trusted hold marker on the item: "<id> <kind> <ref> <open|done|expired> <created> <updated> <delivers>".
# <delivers> is `true` only for a pr_on_branch marker with ` delivers=true` (#10881).
unblock_latest_hold()
{
	jq -r --arg login "${UNBLOCK_LOGIN}" --arg item "${ITEM}" '
		[.[] | select((.user.login // "") == $login)
			| . as $c
			| ((.body // "") | split("\n") | map(select(test("\\S"))) | last // "" | rtrimstr("\r")) as $last
			| ($last | capture("^<!-- ai:unblock-wait:v1 item=(?<item>[0-9]+) hold=(?<kind>pr_on_branch|item_closed|placeholder_retired|pr_check_green|workflow_run|pr_mergeable) ref=(?<ref>[A-Za-z0-9_./@%-]{1,120})(?<delivers> delivers=true)?(?: (?<state>done|expired))? -->$")?) as $m
			| select($m.item == $item)
			| {id: $c.id, kind: $m.kind, ref: $m.ref, state: ($m.state // "open"), at: ($c.created_at // ""), updated: ($c.updated_at // $c.created_at // ""),
				delivers: (($m.delivers // "") != "" and $m.kind == "pr_on_branch")}]
		| sort_by(.at) | last // empty
		| "\(.id) \(.kind) \(.ref) \(.state) \(.at) \(.updated) \(.delivers)"
	' "${RUNTIME_DIR}/item_comments.json" 2>/dev/null || true
}

# Whether a trusted comment newer than the hold created at $1 opens with a
# slash command: a person (or the pipeline) resumed the item while the hold was
# open, so a later block must not inherit that hold and wait out its lifetime.
unblock_hold_resumed_since()
{
	[ -n "$1" ] || return 1
	jq -e --arg login "${UNBLOCK_LOGIN}" --arg at "$1" '
		any(.[]; ((.created_at // "") > $at)
			and (((.user.login // "") == $login) or ((.author_association // "") | IN("OWNER", "MEMBER", "COLLABORATOR")))
			and ((.body // "") | sub("\\A\\s+"; "") | test("\\A/[A-Za-z]")))
	' "${RUNTIME_DIR}/item_comments.json" >/dev/null 2>&1
}

# What ends a hold, as told to the person reading the hold comment.
unblock_hold_resume_hint()
{
	case "$1" in
		placeholder_retired) printf 'The unblock judge counts that step as done only once a repository Actions variable or secret named `%s` exists. For any other step (a label repair, say), do the step and then post this item'"'"'s resume command yourself; otherwise the judge decides again when the hold expires.' "$2" ;;
		pr_check_green) printf 'The unblock judge re-checks the pull request'"'"'s CI on each run, and the check-triage gate closes this item with evidence once the check passes on the pull request'"'"'s current head.' ;;
		workflow_run) printf 'The unblock judge reads the newest completed runs of workflow `%s` on `%s` on each run, and resumes this item once a run that started after this hold has completed. A workflow that never runs again ends the hold when it expires.' "${2%%@*}" "${2#*@}" ;;
		pr_mergeable)
			printf 'The unblock judge re-reads pull request #%s'"'"'s merge state on each run and posts `/judge_resume --reset-recovery` once it merges without conflicts; merge the default branch into the integration branch and push to clear it.' "$2"
			# Issue #11273: the conflicting files and the exact merge, when the
			# integration-cap route wrote them (one line, fixed label).
			if [ -n "${3:-}" ]; then
				printf ' %s' "$3"
			fi
			;;
		*) printf 'The unblock judge resumes this item afterwards.' ;;
	esac
}

# The check name a pr_check_green hold ref carries (<pr>@<percent-encoded
# name>, issue #8671), decoded for display: control characters become spaces
# and backticks become quotes. Prints nothing for a malformed ref.
unblock_hold_check_name()
{
	unblock_py -I -B -c '
import sys
import unicodedata
from urllib.parse import unquote

pr, sep, encoded = sys.argv[1].partition("@")
if sep and pr.isdigit() and encoded:
	name = "".join(" " if unicodedata.category(char).startswith("C") else char for char in unquote(encoded))
	print(name.replace("`", chr(39))[:100])
' "$1" 2>/dev/null || true
}

unblock_hold_description()
{
	case "$1" in
		pr_on_branch) printf 'pull request #%s merged and on `%s`' "${2%%@*}" "${2#*@}" ;;
		item_closed) printf '#%s closed' "$2" ;;
		placeholder_retired) printf 'operator step `%s` done' "$2" ;;
		pr_check_green) printf 'the `%s` check passing on pull request #%s'"'"'s current head' "$(unblock_hold_check_name "$2")" "${2%%@*}" ;;
		workflow_run) printf 'a run of workflow `%s` on `%s` that starts after this hold' "${2%%@*}" "${2#*@}" ;;
		pr_mergeable) printf 'pull request #%s merging without conflicts' "$2" ;;
	esac
}

# pr_check_green (issue #8671): read from the check-triage gate verdict this
# run already computed (Q129 caches it in triage_resolution.json), else from
# one dry-run gate. met: resolved; unmet: the PR is still open; impossible:
# the PR is closed or merged, the item is not a trusted check-triage issue, or
# it triaged another PR or check; unknown: anything unreadable.
unblock_pr_check_green_condition()
{
	local hold_pr="$1" hold_check gate_json gate_status gate_state gate_rc=0 default_branch
	hold_check="$(unblock_py -I -B -c '
import sys
from urllib.parse import unquote
print(unquote(sys.argv[1]))
' "$2" 2>/dev/null)" || { echo unknown; return 0; }
	if [ -s "${RUNTIME_DIR}/triage_resolution.json" ] \
		&& jq -e --argjson item "${ITEM}" '.issue == $item' "${RUNTIME_DIR}/triage_resolution.json" >/dev/null 2>&1; then
		gate_json="$(cat "${RUNTIME_DIR}/triage_resolution.json")"
	else
		[ -f "${SUPPORT_DIR}/scripts/check_triage_resolution.py" ] || { echo unknown; return 0; }
		default_branch="$(git -C "${TARGET_DIR:-${SUPPORT_DIR}}" symbolic-ref --quiet --short HEAD 2>/dev/null || true)"
		if [ -z "${default_branch}" ]; then
			default_branch="$(gh api "repos/${REPOSITORY}" --jq '.default_branch // ""' 2>/dev/null || true)"
		fi
		[[ "${default_branch}" =~ ^[A-Za-z0-9._/-]{1,100}$ ]] || { echo unknown; return 0; }
		gate_json="$(unblock_py "${SUPPORT_DIR}/scripts/check_triage_resolution.py" gate --issue-json "${RUNTIME_DIR}/item.json" \
			--repo "${REPOSITORY}" --issue-number "${ITEM}" --default-branch "${default_branch}" --dry-run 2>/dev/null)" || gate_rc=$?
		[ "${gate_rc}" -eq 0 ] || { echo unknown; return 0; }
	fi
	gate_status="$(jq -r '.status // ""' <<< "${gate_json}" 2>/dev/null || true)"
	case "${gate_status}" in
		not_triage) echo impossible; return 0 ;;
		resolved|already_resolved|unverified) ;;
		*) echo unknown; return 0 ;;
	esac
	# A verdict that names no PR or check could not read the issue: try later.
	if ! jq -e '(.pr | type) == "number" and (.check_name | type) == "string"' <<< "${gate_json}" >/dev/null 2>&1; then
		echo unknown
		return 0
	fi
	if ! jq -e --argjson pr "${hold_pr}" --arg check "${hold_check}" '.pr == $pr and .check_name == $check' <<< "${gate_json}" >/dev/null 2>&1; then
		echo impossible
		return 0
	fi
	case "${gate_status}" in
		resolved|already_resolved) echo met; return 0 ;;
	esac
	gate_state="$(jq -r '.pr_state // ""' <<< "${gate_json}" 2>/dev/null || true)"
	case "${gate_state}" in
		open) echo unmet ;;
		closed|merged) echo impossible ;;
		*) echo unknown ;;
	esac
}

# workflow_run (issue #11231): met once a completed run of workflow file $1
# on branch $2 in this repository (among the newest 20) that did work started
# after the hold marker's created_at ($3); unmet while none did (or no run completed yet); unknown
# for a malformed ref or bound, or a failed read, so the hold waits and still
# ends at UNBLOCK_JUDGE_WAIT_MAX_DAYS. A run counts only when it *started*
# after the hold: a run already in progress when the judge chose `wait` may
# lack what the item waits for.
unblock_workflow_run_condition()
{
	local wr_file="$1" wr_branch="$2" wr_since="$3" wr_cache wr_key wr_runs="" wr_started wr_tmp
	local wr_from="" wr_queue_h="${ZOMBIE_RUN_MAX_QUEUED_HOURS:-24}" wr_since_s=""
	local wr_ts_re='^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$'
	# Defence in depth: the ledger validated the ref before the marker was posted.
	if ! [[ "${wr_file}" =~ ^[A-Za-z0-9_.-]{1,100}\.ya?ml$ ]] || [[ "${wr_file}" == *..* ]] \
		|| ! [[ "${wr_branch}" =~ ^[A-Za-z0-9._/-]{1,100}$ ]] || [[ "${wr_branch}" == *..* ]] \
		|| [[ "${wr_branch}" == *//* ]] || [[ "${wr_branch}" == [-./]* ]] || [[ "${wr_branch}" == */.* ]] \
		|| [[ "${wr_branch}" == *[./] ]] || [[ "${wr_branch}" == *.lock ]] || [[ "${wr_branch}" == *.lock/* ]]; then
		echo unknown
		return 0
	fi
	[[ "${wr_since}" =~ ${wr_ts_re} ]] || { echo unknown; return 0; }
	# Listing lower bound: the hold time minus the queued-run allowance
	# (ZOMBIE_RUN_MAX_QUEUED_HOURS, default 24, as the #9473 reaper), so a run
	# queued before the hold that started after it is still listed; the
	# start-time check below decides. Any date failure falls back to the hold time.
	# Same 1-5 digit grammar as zombie_queued_cutoff_epoch (scripts/gh_helpers.sh);
	# stderr only, since stdout carries the condition status.
	if ! [[ "${wr_queue_h}" =~ ^[0-9]{1,5}$ ]]; then
		echo "::warning::ZOMBIE_RUN_MAX_QUEUED_HOURS is not a whole number of hours; workflow_run hold listing uses 24" >&2
		wr_queue_h=24
	fi
	wr_since_s="$(date -u -d "${wr_since}" +%s 2>/dev/null || true)"
	if [[ "${wr_since_s}" =~ ^[0-9]{1,12}$ ]]; then
		wr_from="$(date -u -d "@$(( wr_since_s - 10#${wr_queue_h} * 3600 ))" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || true)"
	fi
	[[ "${wr_from}" =~ ${wr_ts_re} ]] || wr_from="${wr_since}"
	# In-run cache: this function runs inside $(...), so a shell variable would
	# not survive; the run id in the key keeps a reused RUNTIME_DIR from serving
	# an older run's answer. Only successful reads are cached.
	wr_cache="${RUNTIME_DIR}/hold_workflow_runs.json"
	wr_key="${GITHUB_RUN_ID:-local}|${GITHUB_RUN_ATTEMPT:-1}|${wr_file}|${wr_branch}|${wr_since}|${wr_from}"
	if [ -s "${wr_cache}" ]; then
		wr_runs="$(jq -c --arg k "${wr_key}" '.[$k] // empty | select((.runs | type) == "array")' "${wr_cache}" 2>/dev/null || true)"
	fi
	if [ -z "${wr_runs}" ]; then
		# API hygiene (CLAUDE.md §14): calls audited in this script:
		# unblock_placeholder_recurrence_check lists actions/workflows/<file>/runs
		# (cache HEAL_STALE_RUNS_CACHE_JSON, key repo|file|branch), but for the
		# heal source repository with event=push and per_page=green_runs+10, and
		# only for ai:workflow-heal items, so neither its query nor its cache
		# fits. No other call in the judge lists one workflow's runs. One page of
		# up to 20 runs per distinct (file, branch, hold time) per judge run,
		# cached above. `created>=<hold time minus the queue allowance>` keeps
		# older runs off the page, so they cannot push a qualifying run off it;
		# a run queued before the hold still counts once it started after it.
		wr_runs="$(gh api -X GET "repos/${REPOSITORY}/actions/workflows/${wr_file}/runs" \
			-f branch="${wr_branch}" -f status=completed -f created=">=${wr_from}" -F per_page=20 2>/dev/null \
			| jq -c 'select(type == "object" and ((.workflow_runs | type) == "array"))
				| {runs: [.workflow_runs[] | {id, status, conclusion, started: (.run_started_at // .created_at // ""),
					repo: (.head_repository.full_name // ""), event: (.event // "")}]}' 2>/dev/null)" || wr_runs=""
		[ -n "${wr_runs}" ] && [ "${wr_runs}" != "null" ] || { echo unknown; return 0; }
		wr_tmp="${wr_cache}.tmp.$$"
		if { if [ -s "${wr_cache}" ] && jq -e 'type == "object"' "${wr_cache}" >/dev/null 2>&1; then cat "${wr_cache}"; else echo '{}'; fi; } \
			| jq -c --arg k "${wr_key}" --argjson v "${wr_runs}" '.[$k] = $v' > "${wr_tmp}" 2>/dev/null; then
			mv -f "${wr_tmp}" "${wr_cache}" 2>/dev/null || rm -f "${wr_tmp}"
		else
			rm -f "${wr_tmp}"
		fi
	fi
	# The condition is existential: any run in the page that did work and
	# started after the hold meets it, so a newer no-work run never masks an
	# earlier qualifying one. A run that did no work (cancelled, e.g. by a
	# concurrency group, skipped, startup_failure, stale, action_required: a
	# run still waiting for approval ran no job) produced no log or result and
	# is ignored; failure and timed_out runs still count, since they may hold
	# the awaited log line. A run whose head repository is another repository
	# (a fork pull request on a same-named branch) is not a run of this
	# repository's branch and is ignored too, as is a pull request run with no
	# head repository (its fork was deleted). No working run: unmet. A working
	# run with no usable start time and none qualifying: unknown. Both are
	# GitHub UTC `Z` timestamps of one fixed width: string order is time order.
	wr_started="$(jq -r --arg since "${wr_since}" --arg re "${wr_ts_re}" --arg repo "${REPOSITORY}" '
		[.runs[] | select(((.conclusion // "") as $c | any(["cancelled", "skipped", "startup_failure", "stale", "action_required"][]; . == $c)) | not)
			| select(((.repo // "") | ascii_downcase) as $r | $r == ($repo | ascii_downcase)
				or ($r == "" and (((.event // "") | type) != "string" or ((.event // "") | test("^pull_request") | not))))] as $w
		| def usable: ((.started | type) == "string") and (.started | test($re));
		if ($w | length) == 0 then "unmet"
		elif any($w[]; usable and .started > $since) then "met"
		elif any($w[]; usable | not) then "unknown"
		else "unmet" end' <<< "${wr_runs}" 2>/dev/null | head -n 1 || true)"
	# Issue #11512: an unmet hold whose page has no run of this repository at
	# all (any conclusion, same rule as above) may name a branch the workflow
	# never runs on. Hand it to the branch check in the hold loop through a
	# file: this function runs inside $(...), so a shell variable would not
	# survive. The status printed below does not change.
	if [ "${wr_started}" = "unmet" ] && jq -e --arg repo "${REPOSITORY}" '
		[.runs[] | select(((.repo // "") | ascii_downcase) as $r | $r == ($repo | ascii_downcase)
			or ($r == "" and (((.event // "") | type) != "string" or ((.event // "") | test("^pull_request") | not))))]
		| length == 0' <<< "${wr_runs}" >/dev/null 2>&1; then
		printf 'unseen\n' > "${RUNTIME_DIR}/hold_workflow_run_branch_unseen" 2>/dev/null || true
	fi
	case "${wr_started}" in
		met|unmet) echo "${wr_started}" ;;
		*) echo unknown ;;
	esac
}

# Issue #11512: one projected runs read of workflow file $3 for the
# workflow_run branch check, cached in cache file $1 under key $2. With branch
# $4 it asks whether the workflow ran there since $5 (newest 30, no status
# filter; no time filter when $5 is empty); without it, it lists the newest 100
# runs on any branch created since $5 (no time filter when $5 is empty). Prints
# {runs: [{repo, event, branch}]}, or nothing for a failed or malformed read
# (never cached).
unblock_workflow_run_branch_read()
{
	local wb_cache="$1" wb_key="$2" wb_file="$3" wb_branch="${4:-}" wb_since="${5:-}" wb_runs="" wb_tmp
	local -a wb_query=(-F per_page=100)
	if [ -s "${wb_cache}" ]; then
		wb_runs="$(jq -c --arg k "${wb_key}" '.[$k] // empty | select((.runs | type) == "array")' "${wb_cache}" 2>/dev/null || true)"
	fi
	if [ -n "${wb_runs}" ]; then
		printf '%s\n' "${wb_runs}"
		return 0
	fi
	# 30, not 5: fork pull request runs on a branch of the same name are not
	# evidence and must not fill the page that answers "did it run here lately".
	[ -n "${wb_branch}" ] && wb_query=(-f branch="${wb_branch}" -F per_page=30)
	# The time bound: an old run on the branch (e.g. a gate dispatched on main
	# before the promote cycle pinned it to another branch) must not keep a
	# hold on a branch the workflow no longer runs on.
	[ -n "${wb_branch}" ] && [ -n "${wb_since}" ] && wb_query=(-f branch="${wb_branch}" -f created=">=${wb_since}" -F per_page=30)
	# Check 2 uses the same window: a run older than it on the hold's branch
	# (check 1 found none inside it) or on a dead branch is no evidence of
	# where the workflow runs now, so it must neither keep nor steer the hold.
	[ -z "${wb_branch}" ] && [ -n "${wb_since}" ] && wb_query=(-f created=">=${wb_since}" -F per_page=100)
	# API hygiene (CLAUDE.md §14): calls audited in this script:
	# unblock_workflow_run_condition lists this workflow's runs too, but only
	# on the hold's branch, with status=completed and created>=<hold time minus
	# the queue allowance>, so it can show neither an older run on the branch
	# nor a run on another branch. unblock_placeholder_recurrence_check lists
	# actions/workflows/<file>/runs for the heal source repository with
	# event=push (cache HEAL_STALE_RUNS_CACHE_JSON), so neither its query nor
	# its cache fits. Cost: at most two calls per distinct (file, branch) per
	# judge run (the second only when the first finds no run), made only when
	# a workflow_run hold is recorded or for an unmet hold whose filtered page
	# has no run of this repository; cached in hold_workflow_branches.json.
	wb_runs="$(gh api -X GET "repos/${REPOSITORY}/actions/workflows/${wb_file}/runs" "${wb_query[@]}" 2>/dev/null \
		| jq -c 'select(type == "object" and ((.workflow_runs | type) == "array"))
			| {runs: [.workflow_runs[] | select(type == "object")
				| {repo: (.head_repository.full_name // ""), event: (.event // ""), branch: (.head_branch // "")}]}' 2>/dev/null)" || wb_runs=""
	[ -n "${wb_runs}" ] && [ "${wb_runs}" != "null" ] || return 0
	wb_tmp="${wb_cache}.tmp.$$"
	if { if [ -s "${wb_cache}" ] && jq -e 'type == "object"' "${wb_cache}" >/dev/null 2>&1; then cat "${wb_cache}"; else echo '{}'; fi; } \
		| jq -c --arg k "${wb_key}" --argjson v "${wb_runs}" '.[$k] = $v' > "${wb_tmp}" 2>/dev/null; then
		mv -f "${wb_tmp}" "${wb_cache}" 2>/dev/null || rm -f "${wb_tmp}"
	else
		rm -f "${wb_tmp}"
	fi
	printf '%s\n' "${wb_runs}"
}

# Issue #11512: does a workflow_run hold on file $1 and branch $2 name a branch
# the workflow runs on? Prints the one-line JSON of `unblock_ledger.py
# workflow-run-branch-check`: decision keep, correct (with `to`, the only
# branch its recent runs of this repository are on) or reject. Check 1 asks
# whether the workflow ran on the branch within the last
# UNBLOCK_JUDGE_WAIT_MAX_DAYS (one hold lifetime: a branch with no run in that
# time would let a hold there expire unmet anyway); only when it did not, check
# 2 reads the newest runs on any branch in the same window. A malformed ref, a failed read or a
# failed helper prints `keep`, so the hold stays as it is. When the time bound
# cannot be computed, neither check has a time filter, which can only keep more.
unblock_workflow_run_branch_check()
{
	local wb_file="$1" wb_branch="$2" wb_cache wb_prefix wb_ever="" wb_recent="" wb_json="" wb_ledger wb_now_s="" wb_since=""
	local wb_ever_file="${RUNTIME_DIR}/hold_branch_check_ever.json" wb_recent_file="${RUNTIME_DIR}/hold_branch_check_recent.json"
	# Same ref validation as unblock_workflow_run_condition.
	if ! [[ "${wb_file}" =~ ^[A-Za-z0-9_.-]{1,100}\.ya?ml$ ]] || [[ "${wb_file}" == *..* ]] \
		|| ! [[ "${wb_branch}" =~ ^[A-Za-z0-9._/-]{1,100}$ ]] || [[ "${wb_branch}" == *..* ]] \
		|| [[ "${wb_branch}" == *//* ]] || [[ "${wb_branch}" == [-./]* ]] || [[ "${wb_branch}" == */.* ]] \
		|| [[ "${wb_branch}" == *[./] ]] || [[ "${wb_branch}" == *.lock ]] || [[ "${wb_branch}" == *.lock/* ]]; then
		echo '{"decision":"keep","reason":"invalid_ref"}'
		return 0
	fi
	wb_cache="${RUNTIME_DIR}/hold_workflow_branches.json"
	wb_prefix="${GITHUB_RUN_ID:-local}|${GITHUB_RUN_ATTEMPT:-1}|${wb_file}"
	wb_ledger="${SUPPORT_DIR}/scripts/unblock_ledger.py"
	wb_now_s="$(date -u -d "$(unblock_now)" +%s 2>/dev/null || true)"
	if [[ "${wb_now_s}" =~ ^[0-9]{1,12}$ ]]; then
		wb_since="$(date -u -d "@$(( wb_now_s - $(unblock_wait_max_hours) * 3600 ))" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || true)"
	fi
	[[ "${wb_since}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] || wb_since=""
	wb_ever="$(unblock_workflow_run_branch_read "${wb_cache}" "${wb_prefix}|${wb_branch}" "${wb_file}" "${wb_branch}" "${wb_since}")"
	if [ -z "${wb_ever}" ] || ! printf '%s\n' "${wb_ever}" > "${wb_ever_file}" 2>/dev/null; then
		echo '{"decision":"keep","reason":"read_failed"}'
		return 0
	fi
	wb_json="$(unblock_py "${wb_ledger}" workflow-run-branch-check --workflow "${wb_file}" --branch "${wb_branch}" \
		--repository "${REPOSITORY}" --ever-runs-file "${wb_ever_file}" 2>/dev/null)" || wb_json=""
	if [ "$(jq -r '.reason // ""' <<< "${wb_json}" 2>/dev/null || true)" = "needs_recent" ]; then
		# A bounded page is cached under its own key, never shared with an unbounded one.
		wb_recent="$(unblock_workflow_run_branch_read "${wb_cache}" "${wb_prefix}|*${wb_since:+|bounded}" "${wb_file}" "" "${wb_since}")"
		if [ -z "${wb_recent}" ] || ! printf '%s\n' "${wb_recent}" > "${wb_recent_file}" 2>/dev/null; then
			echo '{"decision":"keep","reason":"read_failed"}'
			return 0
		fi
		wb_json="$(unblock_py "${wb_ledger}" workflow-run-branch-check --workflow "${wb_file}" --branch "${wb_branch}" \
			--repository "${REPOSITORY}" --ever-runs-file "${wb_ever_file}" --recent-runs-file "${wb_recent_file}" 2>/dev/null)" || wb_json=""
	fi
	wb_json="$(jq -c 'select(type == "object" and (.decision == "keep" or .decision == "correct" or .decision == "reject"))' \
		<<< "${wb_json}" 2>/dev/null | head -n 1 || true)"
	[ -n "${wb_json}" ] || wb_json='{"decision":"keep","reason":"helper_failed"}'
	printf '%s\n' "${wb_json}"
}

# Issue #11512: one sentence for a comment on why a workflow_run hold on file
# $2 and branch $3 was rejected, from the branch-check JSON $1. The wording
# follows the helper's reason, and only names that pass the branch rule are shown.
unblock_workflow_run_branch_reject_note()
{
	local rn_json="$1" rn_file="$2" rn_branch="$3" rn_count rn_names rn_days
	rn_days="$(( $(unblock_wait_max_hours) / 24 ))"
	rn_count="$(jq -r '.observed_count // 0' <<< "${rn_json}" 2>/dev/null | tr -cd '0-9' | cut -c1-6)"
	rn_names="$(jq -r '[.observed[]? | select(type == "string" and test("^[A-Za-z0-9._/-]{1,100}$")) | "`" + . + "`"] | join(", ")' \
		<<< "${rn_json}" 2>/dev/null || true)"
	if [ "$(jq -r '.reason // ""' <<< "${rn_json}" 2>/dev/null || true)" = "invalid_branch" ]; then
		printf '%s\n' "Workflow \`${rn_file}\` has not run on \`${rn_branch}\` in the last ${rn_days} days; its recent runs are all on one other branch${rn_names:+ (${rn_names})}, whose name a hold cannot use."
	else
		printf '%s\n' "Workflow \`${rn_file}\` has not run on \`${rn_branch}\` in the last ${rn_days} days; its recent runs are on ${rn_count:-0} other branches${rn_names:+ (${rn_names})}."
	fi
}

# Phase 6 (R4a, #9967) hold switches: on unless the value is `false`
# (lowercased, whitespace removed); unset or empty keeps the default, on.
unblock_hold_switch_on()
{
	[ "$(printf '%s' "${1:-true}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" != "false" ]
}

# One git fetch into the scratch hold repository $1 from remote $2. GH_TOKEN
# goes into the environment only (GIT_CONFIG_*), never onto a command line,
# as in workflow_failure_heal_intake.sh _git_fetch_diagnosis_ref.
unblock_hold_git_fetch()
{
	local git_dir="$1" remote="$2" auth_header=""
	shift 2
	if [ -n "${GH_TOKEN:-}" ]; then
		auth_header="AUTHORIZATION: basic $(printf 'x-access-token:%s' "${GH_TOKEN}" | base64 | tr -d '\n')"
		GIT_TERMINAL_PROMPT=0 GIT_CONFIG_COUNT=1 \
			GIT_CONFIG_KEY_0="http.${GITHUB_SERVER_URL:-https://github.com}/.extraheader" \
			GIT_CONFIG_VALUE_0="${auth_header}" \
			timeout 120 git --git-dir="${git_dir}" fetch --quiet --no-tags "$@" -- "${remote}" "${UNBLOCK_HOLD_FETCH_REFSPEC}" >/dev/null 2>&1
	else
		GIT_TERMINAL_PROMPT=0 timeout 120 git --git-dir="${git_dir}" fetch --quiet --no-tags "$@" -- "${remote}" "${UNBLOCK_HOLD_FETCH_REFSPEC}" >/dev/null 2>&1
	fi
}

# Whether the squash commit $2 already has a patch-equivalent commit on branch
# $1 (#9242: hotfix #9339 carried #9240's fix to `stable` as another commit).
# UNBLOCK_HOLD_PATCH_EQUIVALENCE_ENABLED (default true). The history goes into
# a scratch bare repository, RUNTIME_DIR/hold-git, never into TARGET_DIR (the
# model's depth-1 read-only tree). `git cherry` is limited to the commit
# itself (`<sha>^..<sha>`): unlimited, it would list every default-branch
# commit the branch lacks. A merge commit (two or more parents) is never
# equivalent. Every failure (fetch, timeout, missing object) returns 1, so the
# hold stays unmet. Prints nothing; writes RUNTIME_DIR/hold_met_reason.
unblock_hold_patch_equivalent()
{
	local branch="$1" sha="$2" git_dir remote parents cherry
	unblock_hold_switch_on "${UNBLOCK_HOLD_PATCH_EQUIVALENCE_ENABLED:-true}" || return 1
	[[ "${branch}" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$ ]] && [[ "${branch}" != *..* ]] || return 1
	[[ "${sha}" =~ ^[0-9a-f]{40}$ ]] || return 1
	git_dir="${RUNTIME_DIR}/hold-git"
	[ -d "${git_dir}" ] || git init --bare -q "${git_dir}" >/dev/null 2>&1 || return 1
	remote="${MOCK_UNBLOCK_HOLD_GIT_REMOTE:-${GITHUB_SERVER_URL:-https://github.com}/${REPOSITORY}.git}"
	UNBLOCK_HOLD_FETCH_REFSPEC="+refs/heads/${branch}:refs/remotes/origin/${branch}" \
		unblock_hold_git_fetch "${git_dir}" "${remote}" --depth=300 || return 1
	UNBLOCK_HOLD_FETCH_REFSPEC="${sha}" unblock_hold_git_fetch "${git_dir}" "${remote}" --depth=2 || return 1
	parents="$(timeout 60 git --git-dir="${git_dir}" rev-list --parents -n 1 "${sha}" -- 2>/dev/null)" || return 1
	[ "$(wc -w <<< "${parents}")" -eq 2 ] || return 1
	cherry="$(timeout 60 git --git-dir="${git_dir}" cherry "refs/remotes/origin/${branch}" "${sha}" "${sha}^" 2>/dev/null)" || return 1
	[ -n "${cherry}" ] || return 1
	grep -qv '^- ' <<< "${cherry}" && return 1
	printf 'patch_equivalent\n' > "${RUNTIME_DIR}/hold_met_reason"
	return 0
}

# Phase 6 (R4a, #9967): whether a standalone ai:workflow-heal item held on an
# operator placeholder has a failure that did not come back (the #9238 /
# #9244 shapes). UNBLOCK_PLACEHOLDER_RECURRENCE_CHECK_ENABLED (default true).
# Reuses workflow_failure_heal.py heal-stale-decision --purpose
# unblock_placeholder, the poller's thresholds (HEAL_STALE_GREEN_RUNS default
# 5, HEAL_STALE_MIN_AGE_HOURS default 24) and its run listing projection
# (_heal_stale_close_check in orchestrate_poll_process.sh). Always writes
# RUNTIME_DIR/hold_recurrence.json {decision, reason, green_runs}; returns 0
# only for `close`. Every read or parse failure keeps the hold (unmet).
unblock_placeholder_recurrence_check()
{
	local heal_py="${SUPPORT_DIR}/scripts/workflow_failure_heal.py" out="${RUNTIME_DIR}/hold_recurrence.json"
	local target_json src_repo src_kind src_number workflow_base stale_branch fb_repo fb_run lookup_json runs_json
	local per_page green_runs min_age source_state owner pulls_json decide_json
	local -a decide_args=()
	printf '{"decision":"keep","reason":"not_checked","green_runs":0}\n' > "${out}"
	unblock_hold_switch_on "${UNBLOCK_PLACEHOLDER_RECURRENCE_CHECK_ENABLED:-true}" || return 1
	[ "${ITEM_KIND:-}" = "issue" ] || return 1
	jq -e 'index("ai:workflow-heal") != null' "${RUNTIME_DIR}/labels.json" >/dev/null 2>&1 || return 1
	jq -e '(.body // "") | contains("<!-- workflow-failure-heal:source=")' "${RUNTIME_DIR}/item.json" >/dev/null 2>&1 || return 1
	[ -f "${heal_py}" ] && [ ! -L "${heal_py}" ] || return 1
	# The trust rule heal_stale_decision applies (_heal_stale_trusted: the
	# pipeline login, a [bot] login or OWNER/MEMBER/COLLABORATOR), checked
	# before the body's markers pick any repository for an authenticated read.
	jq -e --arg u "${UNBLOCK_LOGIN:-}" '(if (.user | type) == "object" and (.user.login | type) == "string" then .user.login
		elif (.author_login | type) == "string" then .author_login else "" end) as $l
		| ($u != "" and $l == $u) or ($l | endswith("[bot]"))
		or ((.author_association // "") as $a | ["OWNER", "MEMBER", "COLLABORATOR"] | index($a) != null)' \
		"${RUNTIME_DIR}/item.json" >/dev/null 2>&1 || return 1
	# Normalized exactly as orchestrate_poll_process.sh does for the same
	# repository variables (six digits, base 10, green runs 1..90); warnings go
	# to stderr because the caller captures this function's stdout.
	green_runs="${HEAL_STALE_GREEN_RUNS:-5}"
	if ! [[ "${green_runs}" =~ ^[0-9]{1,6}$ ]] || [ "$(( 10#${green_runs} ))" -lt 1 ]; then
		echo "::warning::HEAL_STALE_GREEN_RUNS must be a positive integer; defaulting to 5" >&2
		green_runs=5
	fi
	green_runs="$(( 10#${green_runs} ))"
	if [ "${green_runs}" -gt 90 ]; then
		echo "::warning::HEAL_STALE_GREEN_RUNS above 90 cannot be met; using 90" >&2
		green_runs=90
	fi
	min_age="${HEAL_STALE_MIN_AGE_HOURS:-24}"
	if ! [[ "${min_age}" =~ ^[0-9]{1,6}$ ]]; then
		echo "::warning::HEAL_STALE_MIN_AGE_HOURS must be a non-negative integer; defaulting to 24" >&2
		min_age=24
	fi
	min_age="$(( 10#${min_age} ))"
	target_json="$(unblock_py "${heal_py}" heal-stale-decision --stage target --issue-json "${RUNTIME_DIR}/item.json" 2>/dev/null)" || return 1
	jq -e 'type == "object"' <<< "${target_json}" >/dev/null 2>&1 || return 1
	src_repo="$(jq -r '.source_repo // "" | strings' <<< "${target_json}")"
	src_kind="$(jq -r '.source_kind // "" | strings' <<< "${target_json}")"
	[[ "${src_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || return 1
	decide_args=(heal-stale-decision --stage decide --purpose unblock_placeholder --issue-json "${RUNTIME_DIR}/item.json"
		--comments-json "${RUNTIME_DIR}/item_comments.json" --pipeline-login "${UNBLOCK_LOGIN}"
		--green-runs "${green_runs}" --min-age-hours "${min_age}" --now "$(unblock_now)")
	if [ "${src_kind}" = "run" ]; then
		workflow_base="$(jq -r '.workflow // "" | strings' <<< "${target_json}")"
		stale_branch="$(jq -r '.branch // "" | strings' <<< "${target_json}")"
		if [ -z "${workflow_base}" ] || [ -z "${stale_branch}" ]; then
			fb_repo="$(jq -r '.fallback_run.repo // "" | strings' <<< "${target_json}")"
			fb_run="$(jq -r '.fallback_run.run_id // "" | strings' <<< "${target_json}")"
			[ "${fb_repo}" = "${src_repo}" ] && [[ "${fb_run}" =~ ^[1-9][0-9]{0,19}$ ]] || return 1
			# API hygiene (CLAUDE.md §14): the hold path has no earlier read that
			# names the failing workflow; one run read, as the poller does.
			gh api "repos/${fb_repo}/actions/runs/${fb_run}" > "${RUNTIME_DIR}/hold_fallback_run.json" 2>/dev/null || return 1
			lookup_json="$(unblock_py "${heal_py}" heal-stale-decision --stage resolve --run-json "${RUNTIME_DIR}/hold_fallback_run.json" 2>/dev/null)" || return 1
			[ -n "${workflow_base}" ] || workflow_base="$(jq -r '.workflow // "" | strings' <<< "${lookup_json}" 2>/dev/null)"
			[ -n "${stale_branch}" ] || stale_branch="$(jq -r '.branch // "" | strings' <<< "${lookup_json}" 2>/dev/null)"
		fi
		if ! [[ "${workflow_base}" =~ ^[A-Za-z0-9_.-]+\.ya?ml$ ]] || [[ "${workflow_base}" == *..* ]] \
			|| ! [[ "${stale_branch}" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$ ]] || [[ "${stale_branch}" == *..* ]]; then
			return 1
		fi
		runs_json="$(printf '%s' "${HEAL_STALE_RUNS_CACHE_JSON:-{\}}" | jq -c --arg k "${src_repo}|${workflow_base}|${stale_branch}" '.[$k] // empty' 2>/dev/null || true)"
		if [ -z "${runs_json}" ]; then
			per_page=$(( green_runs + 10 ))
			[ "${per_page}" -le 100 ] || per_page=100
			# API hygiene (CLAUDE.md §14): no earlier read in this run lists the
			# workflow's runs; one page, the poller's projection.
			runs_json="$(gh api -X GET "repos/${src_repo}/actions/workflows/${workflow_base}/runs" \
				-f branch="${stale_branch}" -f event=push -f status=completed -F per_page="${per_page}" 2>/dev/null \
				| jq -c 'select(type == "object" and ((.workflow_runs | type) == "array"))
					| {total_count: (.total_count // null), workflow_runs: [.workflow_runs[]
						| {id, html_url, head_sha, head_branch, event, status, conclusion, created_at}]}' 2>/dev/null)" || runs_json=""
		fi
		[ -n "${runs_json}" ] && [ "${runs_json}" != "null" ] || return 1
		printf '%s\n' "${runs_json}" > "${RUNTIME_DIR}/hold_runs.json"
		decide_args+=(--workflow "${workflow_base}" --branch "${stale_branch}" --runs-json "${RUNTIME_DIR}/hold_runs.json")
	elif [ "${src_kind}" = "pr" ]; then
		src_number="$(jq -r '.source_number // "" | tostring' <<< "${target_json}")"
		[[ "${src_number}" =~ ^[1-9][0-9]{0,19}$ ]] || return 1
		# API hygiene (CLAUDE.md §14): the source item's state comes from no
		# earlier read in this run (item.json is the heal issue).
		source_state="$(gh api "repos/${src_repo}/issues/${src_number}" --jq '.state // ""' 2>/dev/null || true)"
		case "${source_state}" in
			closed) decide_args+=(--source-closed true) ;;
			open) decide_args+=(--source-closed false) ;;
			*) return 1 ;;
		esac
	else
		return 1
	fi
	# Like the other hold-condition reads, these make one attempt (they are not
	# on CONSIST-001's gh_retry list): a failed read keeps the hold for the next run.
	# Linked PR: an open implementation PR keeps the item. An unknown answer
	# omits --linked-pr-json (linked_pr_unknown: keep). When this run's #9809
	# lookup (unblock_resolve_implementation_pr) ran, its answer decides with
	# no new call (CLAUDE.md §14): its one GraphQL read covers both the open
	# ai/issue-<n> head PRs and the open same-repository PRs closing the item.
	# A found PR or `ambiguous` keeps the item, `none` means no open PR, and
	# `unreadable`, any other answer or a failed lookup keeps the item. Only a
	# lookup that never ran (routing off, a stop outside its list) falls back
	# to the REST ai/issue-<n> head listing, the one read made before #9809.
	owner="${REPOSITORY%%/*}"
	if [ -n "${UNBLOCK_IMPL_PR_RESULT_FILE:-}" ]; then
		if jq -e '(.pr | type) == "number" or .reason == "ambiguous"' "${UNBLOCK_IMPL_PR_RESULT_FILE}" >/dev/null 2>&1; then
			printf '{"state":"OPEN"}\n' > "${RUNTIME_DIR}/hold_linked_pr.json"
			decide_args+=(--linked-pr-json "${RUNTIME_DIR}/hold_linked_pr.json")
		elif jq -e '.pr == null and .reason == "none"' "${UNBLOCK_IMPL_PR_RESULT_FILE}" >/dev/null 2>&1; then
			printf 'null\n' > "${RUNTIME_DIR}/hold_linked_pr.json"
			decide_args+=(--linked-pr-json "${RUNTIME_DIR}/hold_linked_pr.json")
		fi
	elif [ "${UNBLOCK_IMPL_PR_LOOKUP_FAILED:-}" = "true" ]; then
		: # The lookup ran and failed: no --linked-pr-json, so the hold is kept.
	elif pulls_json="$(gh api "repos/${REPOSITORY}/pulls?state=open&head=${owner}:ai/issue-${ITEM}&per_page=1" 2>/dev/null)" \
		&& jq -e 'type == "array"' <<< "${pulls_json}" >/dev/null 2>&1; then
		if jq -e 'length == 0' <<< "${pulls_json}" >/dev/null 2>&1; then
			printf 'null\n' > "${RUNTIME_DIR}/hold_linked_pr.json"
		else
			printf '{"state":"OPEN"}\n' > "${RUNTIME_DIR}/hold_linked_pr.json"
		fi
		decide_args+=(--linked-pr-json "${RUNTIME_DIR}/hold_linked_pr.json")
	fi
	decide_json="$(unblock_py "${heal_py}" "${decide_args[@]}" 2>/dev/null)" || return 1
	jq -c '{decision: (.decision // "keep"), reason: (.reason // ""), green_runs: (.green_runs // 0)}' <<< "${decide_json}" > "${out}" 2>/dev/null \
		|| { printf '{"decision":"keep","reason":"decision_unavailable","green_runs":0}\n' > "${out}"; return 1; }
	[ "$(jq -r '.decision' "${out}" 2>/dev/null)" = "close" ]
}

# #10383: for an open fix-up a hold `item_closed` waits on, prints
# `escalated` when it is this item's own fix-up (pipeline-authored, first line
# `ai:unblock-fixup:v1 item=<ITEM>`), carries `ai:blocked`, and its newest
# comments page holds the pipeline's `ai:unblock-fixup-escalated:v1` marker
# (the unblock_escalate_fixup test); else `unmet`. $2 is the hold check's
# issue read; at most one comments read, and a failed read is `unmet`.
unblock_hold_fixup_escalated()
{
	local ref="$1" issue_json="$2" count page comments_json
	if ! jq -e --arg login "${UNBLOCK_LOGIN:-}" --arg item "${ITEM:-}" '
		$login != "" and $item != ""
		and (([.labels[]? | if type == "object" then (.name // "") else . end] | index("ai:blocked")) != null)
		and ((.user.login // "") == $login)
		and (((.body // "") | split("\n") | map(rtrimstr("\r")) | map(select(test("\\S"))) | first // "")
			| test("^<!-- ai:unblock-fixup:v1 item=" + $item + " round=[1-9][0-9]* -->$"))
	' <<< "${issue_json}" >/dev/null 2>&1; then
		echo unmet
		return 0
	fi
	count="$(jq -r '.comments // 0' <<< "${issue_json}" 2>/dev/null || true)"
	[[ "${count}" =~ ^[0-9]{1,9}$ ]] || count=0
	page=$(( (count + 99) / 100 ))
	[ "${page}" -ge 1 ] || page=1
	comments_json="$(gh api "repos/${REPOSITORY}/issues/${ref}/comments?per_page=100&page=${page}" 2>/dev/null)" || { echo unmet; return 0; }
	if jq -e --arg login "${UNBLOCK_LOGIN}" --arg ref "${ref}" '
		type == "array" and any(.[]; (.user.login // "") == $login
			and ((.body // "") | split("\n") | map(select(test("\\S"))) | last // "" | rtrimstr("\r"))
				== "<!-- ai:unblock-fixup-escalated:v1 item=\($ref) -->")
	' <<< "${comments_json}" >/dev/null 2>&1; then
		echo escalated
	else
		echo unmet
	fi
}

# Whether a hold's condition holds now: prints met, unmet, impossible (it can
# never be met, so the hold ends) or unknown (a read failed; try later).
unblock_hold_condition()
{
	local kind="$1" ref="$2" pr branch pr_json state merged sha status dir issue_json
	# The hold marker comment's created_at (#11231, workflow_run); empty by default.
	local hold_since="${3:-}"
	case "${kind}" in
		item_closed)
			[[ "${ref}" =~ ^[1-9][0-9]*$ ]] || { echo unknown; return 0; }
			# #10383: the same issue read, widened, so an open fix-up that is
			# blocked and escalated ends the hold (`escalated`); parking needs
			# the needs-human digest.
			if unblock_fixup_head_routing_enabled \
				&& [ "$(printf '%s' "${NEEDS_HUMAN_DIGEST_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" != "false" ]; then
				issue_json="$(gh api "repos/${REPOSITORY}/issues/${ref}" --jq '{state, labels: [.labels[]?.name], user: {login: (.user.login // "")}, body: ((.body // "") | .[0:400]), comments}' 2>/dev/null)" \
					|| { echo unknown; return 0; }
				state="$(jq -r '.state // "" | strings' <<< "${issue_json}" 2>/dev/null | head -n 1 || true)"
				case "${state}" in
					closed) echo met ;;
					open) unblock_hold_fixup_escalated "${ref}" "${issue_json}" ;;
					*) echo unknown ;;
				esac
				return 0
			fi
			state="$(gh api "repos/${REPOSITORY}/issues/${ref}" --jq '.state // ""' 2>/dev/null)" || { echo unknown; return 0; }
			case "${state}" in
				closed) echo met ;;
				open) echo unmet ;;
				*) echo unknown ;;
			esac
			;;
		pr_on_branch)
			pr="${ref%%@*}"
			branch="${ref#*@}"
			if ! [[ "${pr}" =~ ^[1-9][0-9]*$ ]] || [ -z "${branch}" ] || [ "${branch}" = "${ref}" ]; then
				echo unknown
				return 0
			fi
			# #10881: the same read, widened; the delivered close reads the facts
			# from RUNTIME_DIR/hold_pr_facts.json (callers remove it first).
			# #11787: also the head SHA, title and label names, so the own-PR
			# hand-back binds its green statuses to the current head and sees
			# the PR's own holds (same read, no extra call).
			pr_json="$(gh api "repos/${REPOSITORY}/pulls/${pr}" --jq '{state, merged, merge_commit_sha, merged_at, base_ref: (.base.ref // ""), default_branch: (.base.repo.default_branch // ""), head_sha: (.head.sha // ""), title: (.title // ""), labels: [.labels[]?.name]}' 2>/dev/null)" || { echo unknown; return 0; }
			printf '%s\n' "${pr_json}" > "${RUNTIME_DIR}/hold_pr_facts.json" 2>/dev/null || true
			state="$(jq -r '.state // ""' <<< "${pr_json}" 2>/dev/null || true)"
			merged="$(jq -r '.merged // false' <<< "${pr_json}" 2>/dev/null || true)"
			sha="$(jq -r '.merge_commit_sha // ""' <<< "${pr_json}" 2>/dev/null || true)"
			if [ "${merged}" != "true" ]; then
				case "${state}" in
					closed) echo impossible ;;
					open) echo unmet ;;
					*) echo unknown ;;
				esac
				return 0
			fi
			[[ "${sha}" =~ ^[0-9a-f]{40}$ ]] || { echo unknown; return 0; }
			# `behind` or `identical`: the merge commit is already on the branch.
			status="$(gh api "repos/${REPOSITORY}/compare/${branch}...${sha}" --jq '.status // ""' 2>/dev/null)" || { echo unknown; return 0; }
			case "${status}" in
				identical|behind) echo met ;;
				ahead|diverged)
					# #9967: a patch-equivalent commit on the branch also counts.
					if unblock_hold_patch_equivalent "${branch}" "${sha}"; then
						echo met
					else
						echo unmet
					fi
					;;
				*) echo unknown ;;
			esac
			;;
		placeholder_retired)
			[[ "${ref}" =~ ^[A-Z][A-Z0-9_]{2,63}$ ]] && [[ "${ref}" == *_UNSET_OPERATOR_STEP ]] || { echo unknown; return 0; }
			dir="${TARGET_DIR:-${SUPPORT_DIR}}"
			if ! git -C "${dir}" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
				echo unknown
				return 0
			fi
			# The checkout must be readable, but the code is not searched: a
			# placeholder missing from code does not show the step is done. A
			# docs-only operator step (a label repair, say) names it only in
			# changelog.d/ from the start, and the shallow checkout cannot tell
			# "removed from code" from "never in code". Counting that as done
			# resumed bitsafe.io#603 twice while its labels were still wrong.
			# An env-var step is done once a person set it as a repository Actions
			# variable or secret (Q130). Anything else waits until the person resumes
			# the item or the hold reaches UNBLOCK_JUDGE_WAIT_MAX_DAYS. A read error,
			# a missing permission included, keeps the hold waiting.
			if [ "$(gh api "repos/${REPOSITORY}/actions/variables/${ref}" --jq '.name // ""' 2>/dev/null || true)" = "${ref}" ] \
				|| [ "$(gh api "repos/${REPOSITORY}/actions/secrets/${ref}" --jq '.name // ""' 2>/dev/null || true)" = "${ref}" ]; then
				echo met
			elif unblock_placeholder_recurrence_check; then
				# #9967: a heal item whose failure did not come back is closed by
				# the caller (hold_recurrence.json), not resumed.
				echo impossible
			elif unblock_operator_step_resume_enabled >&2 && unblock_placeholder_hold_fixup_merged "${ref}"; then
				# Phase 5a (#10658): the hold's fix-up merged, so the item resumes
				# with the operator step's code off (hold-followup --resumed-dark).
				printf 'resumed_dark\n' > "${RUNTIME_DIR}/hold_met_reason"
				echo met
			else
				echo unmet
			fi
			;;
		pr_check_green)
			[[ "${ref}" =~ ^[1-9][0-9]*@[A-Za-z0-9_.%-]{1,118}$ ]] || { echo unknown; return 0; }
			unblock_pr_check_green_condition "${ref%%@*}" "${ref#*@}"
			;;
		workflow_run)
			# #11231: <file>@<branch>; the bound is the hold comment's created_at.
			[[ "${ref}" == *@* ]] || { echo unknown; return 0; }
			unblock_workflow_run_condition "${ref%%@*}" "${ref#*@}" "${hold_since}"
			;;
		pr_mergeable)
			# Issue #11273: the integration PR merges without conflicts. One pull
			# request read; the facts go to RUNTIME_DIR/integration_cap_pr.json
			# (never hold_pr_facts.json, which the delivered close owns). Met on
			# the conflict signal, not on `clean`: failing checks are not a merge
			# conflict. A null `mergeable` (GitHub still computing) is unknown.
			# Issue #11513: the same read carries base.sha (the re-arm's fallback
			# default-branch head when its one base-branch tip read fails) and head.sha.
			[[ "${ref}" =~ ^[1-9][0-9]*$ ]] || { echo unknown; return 0; }
			rm -f "${RUNTIME_DIR}/integration_cap_pr.json" 2>/dev/null || true
			pr_json="$(gh api "repos/${REPOSITORY}/pulls/${ref}" --jq '{state, merged, mergeable, mergeable_state, base_ref: (.base.ref // ""), base_sha: (.base.sha // ""), head_sha: (.head.sha // "")}' 2>/dev/null)" || { echo unknown; return 0; }
			jq -e 'type == "object"' <<< "${pr_json}" >/dev/null 2>&1 || { echo unknown; return 0; }
			printf '%s\n' "${pr_json}" > "${RUNTIME_DIR}/integration_cap_pr.json" 2>/dev/null || true
			jq -r '
				if .merged == true then "met"
				elif .state == "closed" then "impossible"
				elif .state == "open" and .mergeable == true and ((.mergeable_state // "") != "dirty") then "met"
				elif .state == "open" and .mergeable == false then "unmet"
				else "unknown" end
			' <<< "${pr_json}" 2>/dev/null || echo unknown
			;;
		*) echo unknown ;;
	esac
}

# The placeholder of the trusted operator_step verdict that filed the fix-up
# whose wait marker was posted at $1, when it waits on a person
# (`_UNSET_OPERATOR_STEP`); empty otherwise. The verdict comment, not the
# fix-up, is the record: "Stays off behind `NAME` until the operator step is done."
# Only when the newest verdict before that fix-up wait (the one that filed the
# fix-up) is the operator_step; a later descope fix-up resumes as usual.
unblock_operator_step_placeholder()
{
	jq -r --arg login "${UNBLOCK_LOGIN}" --arg item "${ITEM}" --arg at "$1" '
		[.[] | select((.user.login // "") == $login and (.created_at // "") <= $at)
			| ((.body // "") | split("\n") | map(select(test("\\S")) | rtrimstr("\r"))) as $lines
			| select(($lines | last // "") | test("^<!-- ai:unblock:v1 item=" + $item + " stop=[a-z-]+ fingerprint=[0-9a-f]{12} verdict=[a-z_]+ round=[1-9][0-9]*( override=[a-z_]+)? -->$"))
			| {at: (.created_at // ""), operator_step: (($lines | last) | test(" verdict=operator_step ")), name: ([$lines[] | (capture("^Stays off behind `(?<n>[A-Z][A-Z0-9_]{2,63})` until the operator step is done\\.$")? | .n)] | first // "")}]
		| sort_by(.at) | last // empty | select(.operator_step) | .name
		| select(test("^[A-Z][A-Z0-9_]{2,63}$") and endswith("_UNSET_OPERATOR_STEP"))
	' "${RUNTIME_DIR}/item_comments.json" 2>/dev/null || true
}

# Phase 5a (#10658): whether the fix-up behind a placeholder_retired hold on
# $1 merged. Uses the caller's (unblock_judge_item) parsed fix-up wait:
# `wait_state` done, a numeric `wait_fixup`, and the trusted operator_step
# verdict before `wait_at` naming the same placeholder; a `wait` verdict hold
# with no such fix-up never qualifies. One fix-up read; it must be closed as
# completed with `ai:merged`. A failed read returns 1 (the hold stays unmet).
# Prints nothing.
unblock_placeholder_hold_fixup_merged()
{
	local ref="$1" hold_fixup_json
	[ "${wait_state:-}" = "done" ] || return 1
	[[ "${wait_fixup:-}" =~ ^[1-9][0-9]*$ ]] || return 1
	[ -n "${wait_at:-}" ] && [ -n "${ref}" ] || return 1
	# A hold posted after that fix-up wait was marked done (a later `wait`
	# verdict) belongs to a newer block, not to this fix-up.
	[ -n "${hold_at:-}" ] && [ -n "${wait_updated:-}" ] && [[ ! "${hold_at}" > "${wait_updated}" ]] || return 1
	# A hold posted before that fix-up wait was created belongs to an older block.
	[[ "${hold_at}" > "${wait_at}" ]] || return 1
	[ "$(unblock_operator_step_placeholder "${wait_at}")" = "${ref}" ] || return 1
	hold_fixup_json="$(gh api "repos/${REPOSITORY}/issues/${wait_fixup}" --jq '{state, state_reason, labels: [.labels[]?.name]}' 2>/dev/null)" || return 1
	jq -e '.state == "closed" and .state_reason == "completed" and ((.labels // []) | index("ai:merged") != null)' <<< "${hold_fixup_json}" >/dev/null 2>&1
}

# Phase 5a (#10658): drop the "Operator step `$2` is recorded in ..." comment
# op from ops file $1 when a trusted copy was already posted at or after $3
# (an earlier run posted it, then a later op failed and left the wait or hold
# open). Empty $2 changes nothing. Returns 1 only when the rewrite fails.
unblock_operator_step_dark_dedup()
{
	local dedup_ops_file="$1" dedup_name="$2" dedup_since="$3" dedup_prefix
	[ -n "${dedup_name}" ] || return 0
	dedup_prefix="Operator step \`${dedup_name}\` is recorded in "
	jq -e --arg login "${UNBLOCK_LOGIN}" --arg prefix "${dedup_prefix}" --arg at "${dedup_since}" '
		any(.[]; ((.user.login // "") == $login) and ((.created_at // "") >= $at) and ((.body // "") | startswith($prefix)))
	' "${RUNTIME_DIR}/item_comments.json" >/dev/null 2>&1 || return 0
	jq --arg prefix "${dedup_prefix}" '.ops |= map(select(((.op // "") == "comment" and ((.body // "") | startswith($prefix))) | not))' \
		"${dedup_ops_file}" > "${dedup_ops_file}.tmp" 2>/dev/null && mv -f "${dedup_ops_file}.tmp" "${dedup_ops_file}"
}

# Issue #9484: the same trusted operator_step verdict comment as
# unblock_operator_step_placeholder (wait marker posted at $1), as one JSON
# object {name, kind, instructions}. `kind` is the "Operator step kind:" line
# (`variable_or_secret` or `other`), "" for a verdict comment from before that
# line existed; `instructions` is the "Operator instructions:" line or "".
# Prints nothing when that verdict is not an `_UNSET_OPERATOR_STEP` operator_step.
unblock_operator_step_record()
{
	jq -c --arg login "${UNBLOCK_LOGIN}" --arg item "${ITEM}" --arg at "$1" '
		[.[] | select((.user.login // "") == $login and (.created_at // "") <= $at)
			| ((.body // "") | split("\n") | map(select(test("\\S")) | rtrimstr("\r"))) as $lines
			| select(($lines | last // "") | test("^<!-- ai:unblock:v1 item=" + $item + " stop=[a-z-]+ fingerprint=[0-9a-f]{12} verdict=[a-z_]+ round=[1-9][0-9]*( override=[a-z_]+)? -->$"))
			| {at: (.created_at // ""), operator_step: (($lines | last) | test(" verdict=operator_step ")),
				name: ([$lines[] | (capture("^Stays off behind `(?<n>[A-Z][A-Z0-9_]{2,63})` until the operator step is done\\.$")? | .n)] | first // ""),
				kind: ([$lines[] | (capture("^Operator step kind: `(?<k>[a-z_]{1,40})`\\.$")? | .k)] | first // ""),
				instructions: ([$lines[] | (capture("^Operator instructions: (?<t>.+)$")? | .t)] | first // "")}]
		| sort_by(.at) | last // empty | select(.operator_step)
		| select(.name | test("^[A-Z][A-Z0-9_]{2,63}$") and endswith("_UNSET_OPERATOR_STEP"))
		| {name, kind, instructions}
	' "${RUNTIME_DIR}/item_comments.json" 2>/dev/null || true
}

# Issue #11515 review: returns 0 when the oldest open, trusted `ai:operator-step`
# tracker (the one operator_step_issue.py upsert writes to) already holds an
# entry comment for key $1 posted by this login, ticked or not, whose newest
# (highest-id) entry for the key names the placeholder $2 on its "Stays off until
# then:" line. Only that entry counts, as in upsert and _authoritative_entry_comments
# (the key is reused across rounds, so an earlier round's entry, even one for the
# same step, does not count; an empty $2 matches any entry for the key). Returns 1 when
# it has none or any read fails (fail open: the caller upserts, which posts
# nothing for an identical entry). upsert compares bodies only, so writing over
# an entry a person has ticked would post a fresh pending entry that supersedes it.
# API budget (§14): two reads, the same tracker listing and paginated comments
# read upsert makes; no earlier call in unblock_main reads the tracker, and the
# writer exposes no create-only mode, so neither result can be reused.
unblock_operator_step_entry_exists()
{
	local entry_key="$1" entry_dormant_ref="${2:-}" tracker_listing tracker_number tracker_pages
	tracker_listing="$(gh api "repos/${REPOSITORY}/issues?labels=ai:operator-step&state=open&per_page=30" 2>/dev/null)" || return 1
	tracker_number="$(jq -r '[.[]? | select(type == "object" and (has("pull_request") | not) and ((.number | type) == "number")
		and (((.user.login // "") == "github-actions[bot]") or ((.author_association // "") | IN("OWNER", "MEMBER", "COLLABORATOR")))
		and (((.body // "") | split("\n") | first // "" | sub("^\\s+"; "") | sub("\\s+$"; "")) == "<!-- ai:operator-step:v1 -->"))]
		| sort_by(.number) | first | .number // empty' <<< "${tracker_listing}" 2>/dev/null)" || return 1
	[[ "${tracker_number}" =~ ^[1-9][0-9]*$ ]] || return 1
	tracker_pages="$(gh api --paginate --slurp "repos/${REPOSITORY}/issues/${tracker_number}/comments?per_page=100" 2>/dev/null)" || return 1
	jq -e --arg login "${UNBLOCK_LOGIN}" --arg marker "<!-- ai:operator-step:entry key=${entry_key} -->" --arg ref "${entry_dormant_ref}" '
		$login != "" and ([.[]? | arrays | .[] | select(type == "object" and ((.user.login // "") == $login) and ((.id | type) == "number")
			and (((.body // "") | split("\n") | first // "" | sub("^\\s+"; "") | sub("\\s+$"; "")) == $marker))]
			| max_by(.id) | . != null and ($ref == "" or ((.body // "") | contains("Stays off until then: `" + $ref + "`."))))
	' <<< "${tracker_pages}" >/dev/null 2>&1
}

# Issue #9484: the newest trusted operator-step escalation marker on the item:
# "<id> <ref> <created_at>". Not a hold: it never counts toward MAX_HOLDS_PER_ITEM.
unblock_latest_operator_escalation()
{
	jq -r --arg login "${UNBLOCK_LOGIN}" --arg item "${ITEM}" '
		[.[] | select((.user.login // "") == $login)
			| . as $c
			| ((.body // "") | split("\n") | map(select(test("\\S"))) | last // "" | rtrimstr("\r")) as $last
			| ($last | capture("^<!-- ai:unblock-wait:v1 item=(?<item>[0-9]+) escalated=operator_step ref=(?<ref>[A-Z][A-Z0-9_]{2,63}) -->$")?) as $m
			| select($m.item == $item)
			| {id: $c.id, ref: $m.ref, at: ($c.created_at // "")}]
		| sort_by(.at) | last // empty
		| "\(.id) \(.ref) \(.at)"
	' "${RUNTIME_DIR}/item_comments.json" 2>/dev/null || true
}

# Q129: run the check-triage resolution gate (#7095) that clarify runs. It
# closes an ai:check-triage issue with evidence once its pull request merged
# and the failure is verified fixed on the default branch. Returns 0 when this
# run must stop (closed, or verified but a write failed: retried next run);
# 1 to judge the item as usual.
unblock_check_triage_resolved()
{
	local default_branch verdict status rc=0
	# The gate's own off switch; checked here too so it costs no reads.
	if [ "$(printf '%s' "${CHECK_TRIAGE_RESOLVED_GATE_ENABLED:-true}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" = "false" ]; then
		unblock_log "item=${ITEM} op=triage_resolution outcome=judge status=disabled"
		return 1
	fi
	default_branch="$(git -C "${TARGET_DIR:-${SUPPORT_DIR}}" symbolic-ref --quiet --short HEAD 2>/dev/null || true)"
	if [ -z "${default_branch}" ]; then
		default_branch="$(gh api "repos/${REPOSITORY}" --jq '.default_branch // ""' 2>/dev/null || true)"
	fi
	if ! [[ "${default_branch}" =~ ^[A-Za-z0-9._/-]{1,100}$ ]]; then
		unblock_log "item=${ITEM} op=triage_resolution outcome=skip reason=default_branch_unknown"
		return 1
	fi
	# The pr_check_green hold (issue #8671) reuses this run's verdict.
	rm -f -- "${RUNTIME_DIR}/triage_resolution.json"
	verdict="$(unblock_py "${SUPPORT_DIR}/scripts/check_triage_resolution.py" gate --issue-json "${RUNTIME_DIR}/item.json" \
		--repo "${REPOSITORY}" --issue-number "${ITEM}" --default-branch "${default_branch}" 2>/dev/null)" || rc=$?
	if [ "${rc}" -eq 0 ]; then
		printf '%s\n' "${verdict}" > "${RUNTIME_DIR}/triage_resolution.json" 2>/dev/null || true
	fi
	status="$(jq -r '.status // ""' <<< "${verdict}" 2>/dev/null || true)"
	status="$(printf '%s' "${status}" | tr -cd 'a-z_' | cut -c1-40)"
	if [ "${rc}" -eq 3 ]; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=triage_resolution outcome=skip reason=write_failed"
		return 0
	fi
	if [ "${rc}" -eq 0 ] && { [ "${status}" = "resolved" ] || [ "${status}" = "already_resolved" ]; }; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=triage_resolution outcome=closed status=${status}"
		return 0
	fi
	unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=triage_resolution outcome=judge status=${status:-error} rc=${rc}"
	return 1
}

# The plan-phase blocker (prompts/mode-plan.txt) for an issue with no edits left.
UNBLOCK_NOTHING_TO_IMPLEMENT_REASON="work is already on the planning ref; nothing to implement"

# unblock_nothing_to_implement_blocked (#8470, shared with #9659): 0 when the
# newest trusted "Planning blocked" comment on the item gives the
# nothing-to-implement reason and no trusted implementation plan (the has_plan
# rule in unblock_main) was posted after it; 1 otherwise. Reads only the
# item_comments.json this run already fetched.
unblock_nothing_to_implement_blocked()
{
	jq -e --arg login "${UNBLOCK_LOGIN}" --arg reason "Reason: ${UNBLOCK_NOTHING_TO_IMPLEMENT_REASON}" '
		([.[] | select((.user.login // "") == $login)
			| ((.body // "") | split("\n") | map(rtrimstr("\r"))) as $lines
			| select(($lines | map(select(test("\\S"))) | first // "") == "Planning blocked: human input required.")
			| {at: (.created_at // ""), match: ($lines | index($reason) != null)}]
		| sort_by(.at) | last // {at: "", match: false}) as $block
		| ([.[] | select(((.body // "") | test("(?im)^\\s*implementation\\s+plan\\b")) and (((.user.type // "") == "Bot") or ((.author_association // "") as $a | ["OWNER", "MEMBER", "COLLABORATOR"] | index($a)) or ((.user.login // "") == $login)))
			| (.created_at // "")] | max // "") as $plan
		| $block.match and ($plan == "" or $plan < $block.at)
	' "${RUNTIME_DIR}/item_comments.json" >/dev/null 2>&1
}

# unblock_nothing_to_implement_verified (#10062, Phase 8b): 0 when a comment by
# the pipeline login ends (last non-blank line, CR removed; the
# unblock_fixup_success_noop rule) with exactly
# `<!-- ai:implement-success-noop:v1 issue=<item> -->` and was posted after the
# second-newest trusted "Planning blocked" comment (or there is only one).
# The plan run's verify posts that marker just before its own block comment,
# so the marker belongs to the newest block; a later plan run that blocked
# again (its verify failed or was off) makes it stale. The newest trusted block
# must also carry that verify's pass-but-close-failed note (pnti_note_failed_pass
# in scripts/plan_nothing_to_implement_verify.sh, written into the block by
# plan.yml), so an older marker (for example implement.yml Guard 0's) never
# vouches for a single block whose verify failed, timed out or was off. The
# note must sit on its own `Verify: ` line, so the model-derived `Reason:`
# text cannot satisfy it.
# 1 otherwise. Reads only the item_comments.json this run already fetched; no
# API calls.
unblock_nothing_to_implement_verified()
{
	jq -e --arg login "${UNBLOCK_LOGIN}" --arg marker "<!-- ai:implement-success-noop:v1 issue=${ITEM} -->" \
		--arg pass_note "passed on the planning ref, but the issue could not be closed automatically" '
		([.[] | select((.user.login // "") == $login)
			| select(((.body // "") | split("\n") | map(rtrimstr("\r")) | map(select(test("\\S"))) | first // "") == "Planning blocked: human input required.")]
			| sort_by(.created_at // "")) as $block_comments
		| ($block_comments | map(.created_at // "")) as $blocks
		| (if ($blocks | length) > 1 then $blocks[-2] else "" end) as $floor
		| any((($block_comments | last // {}) | .body // "") | split("\n")[] | rtrimstr("\r");
			startswith("Verify: ") and contains($pass_note))
		and any(.[]; (.user.login // "") == $login
			and (.created_at // "") > $floor
			and (((.body // "") | split("\n") | map(select(test("\\S"))) | last // "" | rtrimstr("\r")) == $marker))
	' "${RUNTIME_DIR}/item_comments.json" >/dev/null 2>&1
}

# unblock_nothing_to_implement_verify_failed (#10728, AUD-001 part 2): 0 when
# the newest trusted "Planning blocked" comment (pipeline login, first
# non-blank line, CR removed, sorted by created_at: the selection of
# unblock_nothing_to_implement_blocked and unblock_nothing_to_implement_verified)
# has a `Verify: ` line whose note is failed or timeout (`did not all pass on
# the planning ref (failed: <detail>)`, `(failed)` or `(timeout)`; see
# pnti_note_failed in scripts/plan_nothing_to_implement_verify.sh, which writes
# timeout notes without a detail; the match also accepts a `(timeout: ...)`
# form in case a detail is added later). 1 otherwise: the env_red note,
# the no_tests note, the pass note, no `Verify: ` line (blocks from before the
# verify existed), or a missing/unreadable comments file all keep today's
# close. The note must sit on its own `Verify: ` line, so the model-derived
# `Reason:` text cannot satisfy it. Reads only the item_comments.json this run
# already fetched; no API calls.
unblock_nothing_to_implement_verify_failed()
{
	# jq -e exits 1 when no failed/timeout note is found; any higher exit
	# (unreadable file, malformed JSON, filter error) still keeps today's close
	# (fail-open) but leaves one stderr line so a broken check is visible.
	local unti_vf_rc=0
	jq -e --arg login "${UNBLOCK_LOGIN}" '
		([.[] | select((.user.login // "") == $login)
			| select(((.body // "") | split("\n") | map(rtrimstr("\r")) | map(select(test("\\S"))) | first // "") == "Planning blocked: human input required.")]
			| sort_by(.created_at // "") | last // {}) as $block
		| any((($block | .body // "") | split("\n")[] | rtrimstr("\r"));
			startswith("Verify: ") and test("did not all pass on the planning ref \\((failed|timeout)[:)]"))
	' "${RUNTIME_DIR}/item_comments.json" >/dev/null 2>&1 || unti_vf_rc=$?
	if [ "${unti_vf_rc}" -gt 1 ]; then
		echo "unblock_judge: item=${ITEM} verify-note check failed (jq exit ${unti_vf_rc}); keeping the nothing-to-implement close" >&2
	fi
	[ "${unti_vf_rc}" -eq 0 ]
}

# unblock_nothing_to_implement_write <fixup token> <comment text> <op> <log extra> [<marker>] [<closed suffix>]
# (#8470, shared with #9808): posts the comment (the text, a blank line, then
# the `<!-- ai:unblock-nothing-to-implement:v1 item=<n> fixup=<token> -->`
# marker; skipped when this login already posted that marker), adds
# `ai:closed` and closes the issue as completed. A failed write logs
# `op=<op> outcome=skip reason=comment_failed|label_failed|close_failed`;
# success sets UNBLOCK_NOTHING_TO_IMPLEMENT_RESULT to `closed` and logs
# `op=<op> outcome=closed`. <log extra> (may be empty) goes after `fixup=` in
# the log line. <marker> (optional) replaces the default marker (#10062's
# verified close uses `... item=<n> verified -->`), and <closed suffix>
# (optional, for example ` reason=verified_noop`) is appended to the
# `outcome=closed` line only. Always returns 0 (this run must stop).
# API budget: at most three writes (comment, label, close), no reads.
unblock_nothing_to_implement_write()
{
	local fixup="$1" close_text="$2" log_op="$3" log_extra="${4:-}" marker="${5:-}" log_closed_suffix="${6:-}" log_head
	log_head="item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fixup=${fixup}${log_extra:+ ${log_extra}} op=${log_op}"
	if [ -z "${marker}" ]; then
		marker="<!-- ai:unblock-nothing-to-implement:v1 item=${ITEM} fixup=${fixup} -->"
	fi
	if jq -e --arg login "${UNBLOCK_LOGIN}" --arg marker "${marker}" \
		'any(.[]; (.user.login // "") == $login and ((.body // "") | sub("\\s+$"; "") | endswith($marker)))' "${RUNTIME_DIR}/item_comments.json" >/dev/null 2>&1; then
		:
	elif ! gh api "repos/${REPOSITORY}/issues/${ITEM}/comments" -f body="${close_text}

${marker}" >/dev/null 2>&1; then
		unblock_log "${log_head} outcome=skip reason=comment_failed"
		return 0
	fi
	if ! gh api -X POST "repos/${REPOSITORY}/issues/${ITEM}/labels" -f "labels[]=ai:closed" >/dev/null 2>&1; then
		unblock_log "${log_head} outcome=skip reason=label_failed"
		return 0
	fi
	if ! gh api -X PATCH "repos/${REPOSITORY}/issues/${ITEM}" -f state=closed -f state_reason=completed >/dev/null 2>&1; then
		unblock_log "${log_head} outcome=skip reason=close_failed"
		return 0
	fi
	UNBLOCK_NOTHING_TO_IMPLEMENT_RESULT="closed"
	unblock_log "${log_head} outcome=closed${log_closed_suffix}"
	return 0
}

# unblock_nothing_to_implement_close <fixup> <done text> <tracking> [<mode>] (#8470): when the
# newest trusted "Planning blocked" comment on a standalone issue gives the
# nothing-to-implement reason, the issue is closed as completed once its
# fix-up is done, instead of getting `/answer`: planning would only reach the
# same block again (#8470 blocked twice, before and after fix-up #8471).
# Orchestrator items (a tracking issue) go to
# unblock_nothing_to_implement_orchestrator_close (#9808), except in verified
# mode, which stays standalone-only. Returns 0 when this
# run must stop (closed, or a write failed: the fix-up wait stays open so the
# next run retries, and the trusted marker is posted once only); 1 to resume
# as usual; it sets UNBLOCK_NOTHING_TO_IMPLEMENT_RESULT to `closed` after a
# close. UNBLOCK_NOTHING_TO_IMPLEMENT_CLOSE_ENABLED=false (default true)
# restores the resume.
# Verified mode (#10062, Phase 8b): an empty <fixup> with a 4th argument of
# `verified` closes the issue without a fix-up when
# unblock_nothing_to_implement_verified finds the plan run's trusted
# success-no-op marker; marker
# `<!-- ai:unblock-nothing-to-implement:v1 item=<n> verified -->`, logged as
# `fixup=none ... reason=verified_noop`. Gated by both
# UNBLOCK_NOTHING_TO_IMPLEMENT_CLOSE_ENABLED and
# PLAN_NOTHING_TO_IMPLEMENT_VERIFY_ENABLED (default true); either off returns 1.
# An empty <fixup> without `verified` (#9946) is the no-wait call site in
# unblock_main: the block came after the fix-up wait ended, or there was never
# a wait (#9215). The comment then names no fix-up, the marker and log carry
# `fixup=none`, and no wait update follows.
# #10728 (AUD-001 part 2): on that no-wait call (empty <fixup>, not verified),
# a failed or timeout `Verify: ` note on the newest trusted block
# (unblock_nothing_to_implement_verify_failed) returns 1 so the item gets a
# normal judge round, logged as `fixup=none op=nothing_to_implement
# outcome=skip reason=verify_failed`. env_red, no_tests, the pass note and no
# note keep the close. UNBLOCK_NOTHING_TO_IMPLEMENT_FAILED_VERIFY_HOLD_ENABLED
# (default true; only `false`, case-insensitive, turns it off) restores the
# blind close. The fix-up, verified and orchestrator calls are unchanged.
# The writes go through unblock_nothing_to_implement_write.
# API budget: at most three writes (comment, label, close), no reads; the
# fix-up caller then marks the fix-up wait `done` (one more write, not
# retried).
unblock_nothing_to_implement_close()
{
	local fixup="$1" done_text="$2" tracking_issue="$3" nti_mode="${4:-}" marker close_text log_fixup log_reason="" nti_fixup_clause=""
	# Verified mode (#10062) applies only to the no-fix-up call.
	if [ -n "${fixup}" ]; then
		nti_mode=""
	fi
	UNBLOCK_NOTHING_TO_IMPLEMENT_RESULT=""
	# #9808: a tracked (orchestrator) issue is closed by its own helper. Verified
	# mode (#10062) is standalone-only and falls through to return 1 below.
	if [ -n "${tracking_issue}" ] && [ "${nti_mode}" != "verified" ]; then
		unblock_nothing_to_implement_orchestrator_close "${fixup}" "${done_text}" "${tracking_issue}"
		return $?
	fi
	if [ "$(printf '%s' "${UNBLOCK_NOTHING_TO_IMPLEMENT_CLOSE_ENABLED:-true}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" = "false" ]; then
		return 1
	fi
	if [ "${nti_mode}" = "verified" ]; then
		# Parsed exactly as scripts/plan_nothing_to_implement_verify.sh parses it.
		case "$(printf '%s' "${PLAN_NOTHING_TO_IMPLEMENT_VERIFY_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
			""|1|true|yes|on) ;;
			*) return 1 ;;
		esac
	fi
	[ "${ITEM_KIND}" = "issue" ] && [ "${ITEM_STOP}" = "blocked" ] && [ -z "${tracking_issue}" ] || return 1
	# A trusted implementation plan (the has_plan rule in unblock_main) posted
	# after that block means planning moved on, so the stale block never closes
	# the issue: it resumes as usual (`/approved`).
	unblock_nothing_to_implement_blocked || return 1
	if [ "${nti_mode}" = "verified" ]; then
		# Phase 8b: only a trusted success-no-op marker bound to the newest block closes.
		unblock_nothing_to_implement_verified || return 1
		log_fixup="none"
		log_reason=" reason=verified_noop"
		marker="<!-- ai:unblock-nothing-to-implement:v1 item=${ITEM} verified -->"
		close_text="Closing as completed: planning found nothing to implement for this issue (\`${UNBLOCK_NOTHING_TO_IMPLEMENT_REASON}\`), and the plan run's verify passed the listed tests on the planning ref (the comment ending in the \`ai:implement-success-noop:v1\` marker) but could not close the issue. A resume command would only stop planning again, so the unblock judge closed the issue instead. Reopen it and reply with \`/reclarify\` if work is still missing."
	else
		# #10728: a failed or timeout verify on the no-wait path is judged, not closed.
		if [ -z "${fixup}" ] \
			&& [ "$(printf '%s' "${UNBLOCK_NOTHING_TO_IMPLEMENT_FAILED_VERIFY_HOLD_ENABLED:-true}" | tr '[:upper:]' '[:lower:]' | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')" != "false" ] \
			&& unblock_nothing_to_implement_verify_failed; then
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fixup=none op=nothing_to_implement outcome=skip reason=verify_failed"
			return 1
		fi
		# #9946: an empty <fixup> names no fix-up and carries `fixup=none`.
		log_fixup="${fixup:-none}"
		if [ -n "${fixup}" ]; then
			nti_fixup_clause=", and fix-up #${fixup} ${done_text}"
		fi
		marker="<!-- ai:unblock-nothing-to-implement:v1 item=${ITEM} fixup=${log_fixup} -->"
		close_text="Closing as completed: planning found nothing to implement for this issue (\`${UNBLOCK_NOTHING_TO_IMPLEMENT_REASON}\`)${nti_fixup_clause}. A resume command would only stop planning again, so the unblock judge closed the issue instead. Reopen it and reply with \`/reclarify\` if work is still missing."
	fi
	unblock_nothing_to_implement_write "${log_fixup}" "${close_text}" "nothing_to_implement" "" "${marker}" "${log_reason}"
}

# unblock_orchestrator_nothing_to_implement_close_enabled (#9808): 0 when
# UNBLOCK_ORCHESTRATOR_NOTHING_TO_IMPLEMENT_CLOSE_ENABLED is unset, empty or
# `true` (any case, whitespace ignored); 1 for `false` (quiet) and for any
# other value (a warning plus an `outcome=skip reason=invalid_flag` log).
unblock_orchestrator_nothing_to_implement_close_enabled()
{
	local raw="${UNBLOCK_ORCHESTRATOR_NOTHING_TO_IMPLEMENT_CLOSE_ENABLED:-}" flag shown
	flag="$(printf '%s' "${raw}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
	case "${flag}" in
		""|true) return 0 ;;
		false) return 1 ;;
	esac
	shown="$(printf '%s' "${raw}" | tr -cd 'A-Za-z0-9_-' | cut -c1-40)"
	echo "::warning::[unblock_judge] invalid UNBLOCK_ORCHESTRATOR_NOTHING_TO_IMPLEMENT_CLOSE_ENABLED=${shown}; orchestrator nothing-to-implement close disabled" >&2
	unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=nothing_to_implement_orchestrator outcome=skip reason=invalid_flag"
	return 1
}

# unblock_nothing_to_implement_orchestrator_close <fixup or ""> <done text or ""> <tracking>
# (#9808): an orchestrator-managed issue whose newest trusted "Planning
# blocked" comment gives the nothing-to-implement reason (and no newer trusted
# implementation plan) has its work on the project's integration branch
# already, so resuming it only loops planning (#9769). It is closed as
# completed with `ai:closed` (the shared write helper and marker; fixup token
# `none` without a fix-up), and the orchestrator poller then counts the
# sub-issue done. Called from unblock_nothing_to_implement_close once a fix-up
# is done, and on unblock_main's main path without one (no round, no model
# call). Same return contract as unblock_nothing_to_implement_close: 0 when
# this run must stop, 1 to keep today's resume.
# UNBLOCK_ORCHESTRATOR_NOTHING_TO_IMPLEMENT_CLOSE_ENABLED=false (default true)
# restores the resume. The flag is checked after the structural conditions so
# an invalid value only warns on runs it would have changed.
# API budget: at most three writes (comment, label, close), no reads.
unblock_nothing_to_implement_orchestrator_close()
{
	local fixup="${1:-}" done_text="${2:-}" tracking_issue="${3:-}" fixup_token fixup_clause
	UNBLOCK_NOTHING_TO_IMPLEMENT_RESULT=""
	[ "${ITEM_KIND}" = "issue" ] && [ "${ITEM_STOP}" = "blocked" ] || return 1
	[[ "${tracking_issue}" =~ ^[1-9][0-9]*$ ]] || return 1
	jq -e 'index("ai:orchestrator-managed") != null' "${RUNTIME_DIR}/labels.json" >/dev/null 2>&1 || return 1
	unblock_nothing_to_implement_blocked || return 1
	unblock_orchestrator_nothing_to_implement_close_enabled || return 1
	fixup_token="none"
	fixup_clause=""
	if [ -n "${fixup}" ]; then
		[[ "${fixup}" =~ ^[1-9][0-9]*$ ]] || return 1
		fixup_token="${fixup}"
		fixup_clause=", and fix-up #${fixup} ${done_text}"
	fi
	unblock_nothing_to_implement_write "${fixup_token}" "Closing as completed: planning found nothing to implement for this issue (\`${UNBLOCK_NOTHING_TO_IMPLEMENT_REASON}\`)${fixup_clause}. A resume command would only stop planning again, so the unblock judge closed the issue instead.
This issue belongs to orchestrator project #${tracking_issue}; its work is already on that project's integration branch, so the orchestrator poller counts it done once it sees it closed with \`ai:closed\`. Reopen it and reply with \`/reclarify\` if work is still missing." \
		"nothing_to_implement_orchestrator" "tracking=${tracking_issue}"
}

# unblock_triage_superseded_body <checked> (#9659): the superseded note. Its
# last line is an `ai:unblock-wait:v1 ... reason=triage_superseded` marker, a
# prefix scripts/unblock_scan.py throttles on (keyed on the comment's
# updatedAt), so a held item is re-dispatched once per --marker-hours instead
# of on every tick; `reason=` (no `hold=`) keeps it out of the hold parsers.
# The once-per-issue `ai:unblock-triage-superseded:v1` marker is the line above.
unblock_triage_superseded_body()
{
	printf '%s' "Planning found the fix for this check failure already on the planning ref (\`${UNBLOCK_NOTHING_TO_IMPLEMENT_REASON}\`), so the unblock judge is not resuming planning: it would only stop here again. This issue now waits for the pull request head's check to pass; the check-triage resolution gate closes it with evidence once the failure is verified fixed on the default branch. Reply with \`/reclarify\` if work is still missing. Last checked ${1:-}.

<!-- ai:unblock-triage-superseded:v1 item=${ITEM} -->
<!-- ai:unblock-wait:v1 item=${ITEM} reason=triage_superseded -->"
}

# unblock_triage_superseded_refresh <comment id> (#9659): re-writes the note so
# its updatedAt restarts the scan's throttle while the item stays held. A
# failed refresh only means an earlier re-dispatch; the next run retries it.
unblock_triage_superseded_refresh()
{
	[[ "${1:-}" =~ ^[1-9][0-9]*$ ]] || return 0
	unblock_patch_comment "$1" "$(unblock_triage_superseded_body "$(unblock_now)")" || true
	return 0
}

# unblock_triage_superseded_note <tracking> (#9659): a standalone
# ai:check-triage issue whose newest trusted "Planning blocked" comment gives
# the nothing-to-implement reason has its fix on the planning ref already, so
# resuming it with `/answer` or `/approved` would only loop planning (#629 in
# shubhodeep1/binance-blessings). This run's Q129 check-triage resolution gate
# verdict (triage_resolution.json, cached by unblock_check_triage_resolved)
# decides: resolved or already_resolved means that gate has closed the issue;
# an unverified verdict posts one trusted note (marker
# `<!-- ai:unblock-triage-superseded:v1 item=<n> -->`, once per issue) saying
# the issue waits for the pull request head's check to pass, and stops the
# run without a resume command. A note older than UNBLOCK_JUDGE_WAIT_MAX_DAYS
# records one trusted `close` round marker (as the judge's own close of an
# issue does, so scripts/unblock_scan.py skips the parked item) and parks the
# item in the needs-human digest (still no resume; a failed marker write, or a
# failed or disabled park, holds and retries next run). Any other verdict (not_triage,
# disabled: the gate will never close the issue) or no cached verdict (gate
# off, missing or errored) judges as usual. A failed note write holds the
# item (no resume) and is retried next run. Returns 0 when this run must
# stop, 1 to judge as usual.
# UNBLOCK_TRIAGE_NOTHING_TO_IMPLEMENT_GATE_ENABLED=false (default true)
# restores the previous behaviour.
# API budget: no reads; at most one note comment per issue, plus, once the
# note expires, one close-marker comment and the needs-human park's label
# and digest read/write. Each held run (already_noted, park_failed,
# marker_failed) re-writes the note once (PATCH): the note's last line is an
# `ai:unblock-wait:v1` marker, so scripts/unblock_scan.py's recent_verdict
# throttle re-dispatches the item once per --marker-hours, not every tick.
# Log key: UNBLOCK_JUDGE ... op=triage_superseded outcome=closed|noted|parked|held|skip reason=<token>
unblock_triage_superseded_note()
{
	local tracking_issue="${1:-}" marker status noted_at triage_noted triage_note_id
	if [ "$(printf '%s' "${UNBLOCK_TRIAGE_NOTHING_TO_IMPLEMENT_GATE_ENABLED:-true}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" = "false" ]; then
		return 1
	fi
	[ "${ITEM_KIND}" = "issue" ] && [ "${ITEM_STOP}" = "blocked" ] && [ -z "${tracking_issue}" ] || return 1
	jq -e 'index("ai:check-triage") != null' "${RUNTIME_DIR}/labels.json" >/dev/null 2>&1 || return 1
	# An empty tracking reference alone does not prove standalone: a managed
	# issue whose `Tracking issue:` line is missing or malformed keeps today's judging.
	jq -e 'index("ai:orchestrator-managed") == null' "${RUNTIME_DIR}/labels.json" >/dev/null 2>&1 || return 1
	unblock_nothing_to_implement_blocked || return 1
	if ! { [ -s "${RUNTIME_DIR}/triage_resolution.json" ] \
		&& jq -e --argjson item "${ITEM}" '.issue == $item' "${RUNTIME_DIR}/triage_resolution.json" >/dev/null 2>&1; }; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=triage_superseded outcome=skip reason=gate_unavailable"
		return 1
	fi
	status="$(jq -r '.status // ""' "${RUNTIME_DIR}/triage_resolution.json" 2>/dev/null || true)"
	status="$(printf '%s' "${status}" | tr -cd 'a-z_' | cut -c1-40)"
	if [ "${status}" = "resolved" ] || [ "${status}" = "already_resolved" ]; then
		# Defensive: the Q129 gate closed the issue and normally returns first.
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=triage_superseded outcome=closed reason=${status}"
		return 0
	fi
	# Only an unverified verdict can later close through the gate; not_triage
	# or disabled never will, so a note would hold the item forever.
	if [ "${status}" != "unverified" ]; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=triage_superseded outcome=skip reason=gate_terminal"
		return 1
	fi
	marker="<!-- ai:unblock-triage-superseded:v1 item=${ITEM} -->"
	# The note carries the marker on its own line (the throttle marker follows
	# it); "<id>|<created_at>" of the newest trusted note, or "none".
	triage_noted="$(jq -r --arg login "${UNBLOCK_LOGIN}" --arg marker "${marker}" '
		[.[] | select((.user.login // "") == $login
			and (((.body // "") | split("\n") | map(rtrimstr("\r") | sub("^\\s+"; "") | sub("\\s+$"; ""))) | index($marker) != null))
			| {at: (.created_at // ""), id: ((.id // "") | tostring)}]
		| if length == 0 then "none" else (sort_by(.at) | last | "\(.id)|\(.at)") end' "${RUNTIME_DIR}/item_comments.json" 2>/dev/null || echo none)"
	noted_at="none"
	triage_note_id=""
	if [ "${triage_noted}" != "none" ] && [[ "${triage_noted}" == *"|"* ]]; then
		triage_note_id="${triage_noted%%|*}"
		noted_at="${triage_noted#*|}"
	fi
	if [ "${noted_at}" != "none" ]; then
		# The hold ends with the wait lifetime: an unverified verdict that never
		# resolves (a linked PR closed unmerged) goes to a person, not held forever.
		if [ -n "${noted_at}" ] && [ "$(unblock_hours_since "${noted_at}")" -ge "$(unblock_wait_max_hours)" ]; then
			# Never resumed (#9659: `/answer` or `/approved` only loops planning):
			# an expired hold is parked in the needs-human digest for a person.
			# A failed or disabled park keeps holding and is retried next run.
			# scripts/unblock_scan.py skips a parked item only when its newest
			# trusted verdict marker is `close` (and throttles on ai:unblock
			# markers only), so, as the judge's own close of an issue does, one
			# trusted `close` round marker is recorded before the park; without it
			# every poller tick would redispatch the parked item. Recorded once
			# after the note (a rerun reuses it), never while the digest is off.
			if [ "$(printf '%s' "${NEEDS_HUMAN_DIGEST_ENABLED:-true}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" != "false" ] \
				&& ! jq -e --arg login "${UNBLOCK_LOGIN}" --arg at "${noted_at}" --arg re "^<!-- ai:unblock:v1 item=${ITEM} stop=${ITEM_STOP} fingerprint=[0-9a-f]{12} verdict=close round=[1-9][0-9]* -->$" \
					'any(.[]; (.user.login // "") == $login and (.created_at // "") >= $at
						and (((.body // "") | split("\n") | map(select(test("\\S")) | rtrimstr("\r")) | last // "") | test($re)))' \
					"${RUNTIME_DIR}/item_comments.json" >/dev/null 2>&1; then
				local triage_close_fp triage_close_round triage_close_marker
				echo '[]' > "${RUNTIME_DIR}/failing_checks.json"
				# Issue #10149: this park runs before unblock_linked_open_pr, so a
				# linked_pr.json left in RUNTIME_DIR must not reach this evidence.
				echo '{}' > "${RUNTIME_DIR}/linked_pr.json"
				unblock_evidence > "${RUNTIME_DIR}/triage_superseded_evidence.json" 2>/dev/null \
					|| echo '{"reason": "unreadable"}' > "${RUNTIME_DIR}/triage_superseded_evidence.json"
				triage_close_fp="$(unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" fingerprint --stop "${ITEM_STOP}" --evidence-file "${RUNTIME_DIR}/triage_superseded_evidence.json" 2>/dev/null | jq -r '.fingerprint // empty' 2>/dev/null || true)"
				triage_close_round="$(jq -r --arg login "${UNBLOCK_LOGIN}" --arg item "${ITEM}" '
					[.[] | select((.user.login // "") == $login)
						| ((.body // "") | split("\n") | map(select(test("\\S")) | rtrimstr("\r")) | last // "")
						| capture("^<!-- ai:unblock:v1 item=" + $item + " stop=[a-z-]+ fingerprint=[0-9a-f]{12} verdict=[a-z_]+ round=(?<r>[1-9][0-9]*)( override=[a-z_]+)? -->$")?
						| .r | tonumber] | (max // 0) + 1' "${RUNTIME_DIR}/item_comments.json" 2>/dev/null || true)"
				triage_close_marker=""
				if [[ "${triage_close_fp}" =~ ^[0-9a-f]{12}$ ]] && [[ "${triage_close_round}" =~ ^[1-9][0-9]*$ ]]; then
					triage_close_marker="$(unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" marker --item "${ITEM}" --stop "${ITEM_STOP}" --fingerprint "${triage_close_fp}" --verdict close --round "${triage_close_round}" 2>/dev/null | jq -r '.marker // empty' 2>/dev/null || true)"
				fi
				if [ -z "${triage_close_marker}" ] || ! gh api "repos/${REPOSITORY}/issues/${ITEM}/comments" -f body="## Unblock judge: \`close\` (round ${triage_close_round})

Reason: planning found nothing to implement and this check-triage issue's check stayed unverified past the wait lifetime, so it is parked in the needs-human digest for a person to decide (#9659). It stays open and keeps its block; no resume command is posted.

${triage_close_marker}" >/dev/null 2>&1; then
					unblock_triage_superseded_refresh "${triage_note_id}"
					unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=triage_superseded outcome=held reason=marker_failed"
					return 0
				fi
			fi
			local -a triage_park_args=(needs-human park --repo "${REPOSITORY}" --item "${ITEM}" --kind issue --stop "${ITEM_STOP}"
				--reason "triage_superseded (the check stayed unverified past the wait lifetime)" --trusted-login "${UNBLOCK_LOGIN}")
			jq -e 'index("ai:needs-human") != null' "${RUNTIME_DIR}/labels.json" >/dev/null 2>&1 && triage_park_args+=(--item-labeled)
			if unblock_py "${SUPPORT_DIR}/scripts/operator_step_issue.py" "${triage_park_args[@]}" > "${RUNTIME_DIR}/triage_superseded_park.json" \
				&& jq -e '.outcome == "parked" or .outcome == "updated"' "${RUNTIME_DIR}/triage_superseded_park.json" >/dev/null 2>&1; then
				if jq -e '.newly_parked == true' "${RUNTIME_DIR}/triage_superseded_park.json" >/dev/null 2>&1; then
					unblock_tg "CRITICAL" "Unblock judge parked check-triage #${ITEM} (its check stayed unverified past the wait lifetime) in needs-human digest #$(jq -r '.issue // "?"' "${RUNTIME_DIR}/triage_superseded_park.json"); a person must decide (${REPOSITORY})."
				fi
				unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=triage_superseded outcome=parked reason=note_expired"
				return 0
			fi
			unblock_triage_superseded_refresh "${triage_note_id}"
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=triage_superseded outcome=held reason=park_failed"
			return 0
		fi
		# Refresh the note so the scan waits --marker-hours before the next check
		# instead of re-dispatching this held item on every tick.
		unblock_triage_superseded_refresh "${triage_note_id}"
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=triage_superseded outcome=noted reason=already_noted"
		return 0
	fi
	if ! gh api "repos/${REPOSITORY}/issues/${ITEM}/comments" -f body="$(unblock_triage_superseded_body "$(unblock_now)")" >/dev/null 2>&1; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=triage_superseded outcome=held reason=comment_failed"
		return 0
	fi
	unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=triage_superseded outcome=noted reason=posted"
	return 0
}

# unblock_fixup_delivered_close <fixup> <done text> <tracking> (#8530): a
# standalone ai:workflow-heal issue, filed by the pipeline login, whose
# `Target branch:` is not the default branch, is closed as completed once its
# fix-up's ai/issue-<fixup> pull request merged into the default branch and
# changed every file the issue lists under `## Affected files`. Resuming it
# would plan on the target branch, which does not have the fix yet, and plan
# the same change again (#8481 after fix-up #8484 / PR #8486).
# Same return contract as unblock_nothing_to_implement_close: 0 when this run
# must stop (closed, or a write failed: the fix-up wait stays open so the next
# run retries, and the trusted marker is posted once only); 1 to resume as
# usual. It sets UNBLOCK_FIXUP_DELIVERED_RESULT to `closed` after a close.
# UNBLOCK_FIXUP_DELIVERED_CLOSE_ENABLED=false (default true) restores the resume.
# API budget (CLAUDE.md §15): at most two reads (the merged ai/issue-<fixup>
# pull request, then its paginated file list), and only after every local
# check passed; three writes on a close (comment, label, close), plus the
# caller's wait update. Any read failure resumes as usual (fail open).
unblock_fixup_delivered_close()
{
	local fixup="$1" done_text="$2" tracking_issue="$3"
	local check_file="${RUNTIME_DIR}/fixup_delivered.json" files_file="${RUNTIME_DIR}/fixup_delivered_files.txt"
	local pr_json pr_number pr_base pr_default pr_sha target marker owner path status reason log_head
	log_head="item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fixup=$(printf '%s' "${fixup}" | tr -cd '0-9' | cut -c1-20) op=fixup_delivered"
	UNBLOCK_FIXUP_DELIVERED_RESULT=""
	if [ "$(printf '%s' "${UNBLOCK_FIXUP_DELIVERED_CLOSE_ENABLED:-true}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" = "false" ]; then
		unblock_log "${log_head} outcome=resume reason=disabled"
		return 1
	fi
	if [ "${ITEM_KIND}" != "issue" ] || [ -n "${tracking_issue}" ] || [ "${done_text}" != "merged" ] || [[ ! "${fixup}" =~ ^[1-9][0-9]*$ ]]; then
		unblock_log "${log_head} outcome=resume reason=not_applicable"
		return 1
	fi
	# Local checks first (no network): the trusted heal body, its single
	# target branch and its Affected files (scripts/unblock_actions.py).
	if ! unblock_py "${SUPPORT_DIR}/scripts/unblock_actions.py" fixup-delivered-body --item-file "${RUNTIME_DIR}/item.json" \
		--repo "${REPOSITORY}" --pipeline-login "${UNBLOCK_LOGIN}" > "${check_file}" 2>/dev/null \
		|| ! jq -e '.status | type == "string"' "${check_file}" >/dev/null 2>&1; then
		unblock_log "${log_head} outcome=resume reason=check_failed"
		return 1
	fi
	status="$(jq -r '.status' "${check_file}")"
	if [ "${status}" != "ok" ]; then
		reason="$(jq -r '.reason // ""' "${check_file}" | tr -cd 'a-z_' | cut -c1-40)"
		unblock_log "${log_head} outcome=resume reason=${reason:-check_failed}"
		return 1
	fi
	target="$(jq -r '.target_branch // ""' "${check_file}" | tr -cd 'A-Za-z0-9._/-' | cut -c1-100)"
	if [ -z "${target}" ]; then
		unblock_log "${log_head} outcome=resume reason=no_target_branch"
		return 1
	fi
	if ! jq -e '(.paths | type == "array") and (.paths | length > 0)' "${check_file}" >/dev/null 2>&1; then
		unblock_log "${log_head} outcome=resume reason=no_affected_files"
		return 1
	fi
	# Read 1: the fix-up's own merged branch, as in unblock_heal_already_fixed.
	owner="${REPOSITORY%%/*}"
	pr_json="$(gh api -X GET "repos/${REPOSITORY}/pulls" -f state=closed -f head="${owner}:ai/issue-${fixup}" -f per_page=10 \
		--jq '[.[] | select(.merged_at != null and .head.ref == "ai/issue-'"${fixup}"'" and ((.head.repo.full_name // "") | ascii_downcase) == ("'"${REPOSITORY}"'" | ascii_downcase))] | sort_by(.merged_at) | last // empty' 2>/dev/null || true)"
	pr_number="$(jq -r '.number // ""' <<< "${pr_json}" 2>/dev/null | tr -cd '0-9' | cut -c1-20)"
	# The head must be this repository's own ai/issue-<fixup> branch.
	if [ -z "${pr_json}" ] || [[ ! "${pr_number}" =~ ^[1-9][0-9]*$ ]] \
		|| ! jq -e --arg ref "ai/issue-${fixup}" --arg repo "${REPOSITORY}" \
			'.merged_at != null and .head.ref == $ref and ((.head.repo.full_name // "") | ascii_downcase) == ($repo | ascii_downcase)' <<< "${pr_json}" >/dev/null 2>&1; then
		unblock_log "${log_head} outcome=resume reason=no_merged_pr"
		return 1
	fi
	pr_base="$(jq -r '.base.ref // ""' <<< "${pr_json}" | tr -cd 'A-Za-z0-9._/-' | cut -c1-100)"
	pr_default="$(jq -r '.base.repo.default_branch // ""' <<< "${pr_json}" | tr -cd 'A-Za-z0-9._/-' | cut -c1-100)"
	pr_sha="$(jq -r '.merge_commit_sha // ""' <<< "${pr_json}" | tr -cd '0-9a-f' | cut -c1-40)"
	if [ -z "${pr_default}" ] || [ "${pr_base}" != "${pr_default}" ]; then
		unblock_log "${log_head} outcome=resume reason=pr_not_on_default pr=${pr_number}"
		return 1
	fi
	if [ "${target}" = "${pr_default}" ]; then
		unblock_log "${log_head} outcome=resume reason=target_is_default pr=${pr_number}"
		return 1
	fi
	# Read 2: the pull request's changed files must cover every affected path.
	if ! gh api -X GET --paginate "repos/${REPOSITORY}/pulls/${pr_number}/files" -f per_page=100 --jq '.[].filename' > "${files_file}" 2>/dev/null; then
		unblock_log "${log_head} outcome=resume reason=pr_files_unavailable pr=${pr_number}"
		return 1
	fi
	while IFS= read -r path; do
		if ! grep -Fxq -- "${path}" "${files_file}"; then
			unblock_log "${log_head} outcome=resume reason=files_not_covered pr=${pr_number}"
			return 1
		fi
	done < <(jq -r '.paths[]' "${check_file}")
	marker="<!-- ai:unblock-fixup-delivered:v1 item=${ITEM} fixup=${fixup} pr=${pr_number} -->"
	if jq -e --arg login "${UNBLOCK_LOGIN}" --arg marker "${marker}" \
		'any(.[]; (.user.login // "") == $login and ((.body // "") | sub("\\s+$"; "") | endswith($marker)))' "${RUNTIME_DIR}/item_comments.json" >/dev/null 2>&1; then
		:
	elif ! gh api "repos/${REPOSITORY}/issues/${ITEM}/comments" -f body="Closing as completed: fix-up #${fixup} (pull request #${pr_number}, merged into \`${pr_default}\`${pr_sha:+ as \`${pr_sha}\`}) changed every file this issue lists under Affected files. This issue targets \`${target}\`, which does not have that commit yet, so planning there would redo the same change. The fix reaches \`${target}\` with the next release. Reopen this issue and reply \`/reclarify\` if work is still missing.

${marker}" >/dev/null 2>&1; then
		unblock_log "${log_head} outcome=skip reason=comment_failed pr=${pr_number}"
		return 0
	fi
	if ! gh api -X POST "repos/${REPOSITORY}/issues/${ITEM}/labels" -f "labels[]=ai:closed" >/dev/null 2>&1; then
		unblock_log "${log_head} outcome=skip reason=label_failed pr=${pr_number}"
		return 0
	fi
	if ! gh api -X PATCH "repos/${REPOSITORY}/issues/${ITEM}" -f state=closed -f state_reason=completed >/dev/null 2>&1; then
		unblock_log "${log_head} outcome=skip reason=close_failed pr=${pr_number}"
		return 0
	fi
	UNBLOCK_FIXUP_DELIVERED_RESULT="closed"
	unblock_log "${log_head} outcome=closed pr=${pr_number}"
	return 0
}

# Issue #10881. Default on: only `false` (any case) turns the delivered close
# and the judge's `cross_referenced_prs` context off.
unblock_hold_delivered_close_enabled()
{
	[ "$(printf '%s' "${UNBLOCK_HOLD_DELIVERED_CLOSE_ENABLED:-true}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" != "false" ]
}

# unblock_hold_delivered_close <hold id> <hold ref> <delivers> <tracking>
# (#10881): a met `pr_on_branch` hold whose trusted marker says the pull
# request delivers the item closes a standalone issue as completed with
# `ai:closed` instead of resuming it, which would re-run implement for work
# that is already done. Only when the pull request merged into the default
# branch and the hold's branch is the default branch; the merge facts come
# from the hold check's pull request read (RUNTIME_DIR/hold_pr_facts.json).
# Same return contract as unblock_fixup_delivered_close: 0 when this run must
# stop (closed, or a write failed: the hold stays open so the next run
# retries, and the trusted marker is posted once only); 1 to resume as usual.
# API budget (CLAUDE.md §15): no read; three writes on a close (comment,
# label, close) plus the hold comment update.
unblock_hold_delivered_close()
{
	local hold_id="$1" hold_ref="$2" hold_delivers="$3" tracking_issue="$4"
	local facts="${RUNTIME_DIR}/hold_pr_facts.json" log_head pr branch merged sha merged_at base_ref default_branch marker
	[ "${hold_delivers}" = "true" ] || return 1
	log_head="item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=hold_delivered ref=${hold_ref}"
	if ! unblock_hold_delivered_close_enabled; then
		unblock_log "${log_head} outcome=resume reason=disabled"
		return 1
	fi
	# An ai:check-triage issue closes only with check evidence (Q129), never
	# on a merged pull request alone (plan.yml promises that evidence). An
	# ai:orchestrator-managed issue closes by its orchestrator path even
	# without a parseable tracking line; unreadable labels fail closed.
	if [ "${ITEM_KIND}" != "issue" ] || [ -n "${tracking_issue}" ] \
		|| ! jq -e 'type == "array" and index("ai:check-triage") == null and index("ai:orchestrator-managed") == null' \
			"${RUNTIME_DIR}/labels.json" >/dev/null 2>&1; then
		unblock_log "${log_head} outcome=resume reason=not_applicable"
		return 1
	fi
	pr="${hold_ref%%@*}"
	branch="${hold_ref#*@}"
	sha="$(jq -r '.merge_commit_sha // "" | strings' "${facts}" 2>/dev/null | head -n 1 || true)"
	if [[ ! "${pr}" =~ ^[1-9][0-9]{0,8}$ ]] || [ "${branch}" = "${hold_ref}" ] || [[ ! "${sha}" =~ ^[0-9a-f]{40}$ ]]; then
		unblock_log "${log_head} outcome=resume reason=facts_unavailable"
		return 1
	fi
	merged="$(jq -r 'if .merged == true then "true" else "false" end' "${facts}" 2>/dev/null || true)"
	if [ "${merged}" != "true" ]; then
		unblock_log "${log_head} outcome=resume reason=not_merged"
		return 1
	fi
	base_ref="$(jq -r '.base_ref // "" | strings' "${facts}" 2>/dev/null | head -n 1 | tr -cd 'A-Za-z0-9._/-' | cut -c1-100)"
	default_branch="$(jq -r '.default_branch // "" | strings' "${facts}" 2>/dev/null | head -n 1 | tr -cd 'A-Za-z0-9._/-' | cut -c1-100)"
	merged_at="$(jq -r '.merged_at // "" | strings' "${facts}" 2>/dev/null | head -n 1 | tr -cd '0-9TZ:.+-' | cut -c1-40)"
	if [ -z "${default_branch}" ] || [ "${base_ref}" != "${default_branch}" ] || [ "${branch}" != "${default_branch}" ]; then
		unblock_log "${log_head} outcome=resume reason=pr_not_on_default"
		return 1
	fi
	marker="<!-- ai:unblock-hold-delivered:v1 item=${ITEM} pr=${pr} -->"
	if jq -e --arg login "${UNBLOCK_LOGIN}" --arg marker "${marker}" \
		'any(.[]; (.user.login // "") == $login and ((.body // "") | sub("\\s+$"; "") | endswith($marker)))' "${RUNTIME_DIR}/item_comments.json" >/dev/null 2>&1; then
		:
	elif ! gh api "repos/${REPOSITORY}/issues/${ITEM}/comments" -f body="Closing as completed: pull request #${pr} merged into \`${default_branch}\` as \`${sha}\`${merged_at:+ (${merged_at})}, and the unblock judge recorded that it delivers this issue, so resuming would re-run implement for work that is already done. Reopen this issue and reply \`/reclarify\` if work is still missing.

${marker}" >/dev/null 2>&1; then
		unblock_log "item=${ITEM} op=hold hold=pr_on_branch ref=${hold_ref} outcome=skip reason=comment_failed"
		return 0
	fi
	if ! gh api -X POST "repos/${REPOSITORY}/issues/${ITEM}/labels" -f "labels[]=ai:closed" >/dev/null 2>&1; then
		unblock_log "item=${ITEM} op=hold hold=pr_on_branch ref=${hold_ref} outcome=skip reason=label_failed"
		return 0
	fi
	if ! gh api -X PATCH "repos/${REPOSITORY}/issues/${ITEM}" -f state=closed -f state_reason=completed >/dev/null 2>&1; then
		unblock_log "item=${ITEM} op=hold hold=pr_on_branch ref=${hold_ref} outcome=skip reason=close_failed"
		return 0
	fi
	unblock_patch_comment "${hold_id}" "Waited for $(unblock_hold_description pr_on_branch "${hold_ref}"); that pull request delivers this item, so the unblock judge closed it as completed instead of posting its resume command.

<!-- ai:unblock-wait:v1 item=${ITEM} hold=pr_on_branch ref=${hold_ref} delivers=true done -->" \
		|| unblock_log "item=${ITEM} op=hold hold=pr_on_branch ref=${hold_ref} outcome=warn reason=hold_refresh_failed"
	unblock_log "item=${ITEM} op=hold hold=pr_on_branch ref=${hold_ref} outcome=closed reason=delivered"
	unblock_tg "DEBUG" "Unblock judge closed #${ITEM} as completed: pull request #${pr} merged into ${default_branch} delivers it (${REPOSITORY})."
	return 0
}

# Q148: a blocked heal issue whose failure was already fixed through a
# sibling (another heal issue for the same source and failure reason, or an
# unblock-judge re-issue of one, closed as completed with ai:merged and a
# merged ai/issue-<N> pull request) is closed as completed with that link
# instead of using a round (#7082 after #7059 / #7065). Returns 0 when this
# run must stop (closed, or a write failed: retried next run); 1 to judge the
# item as usual. Every read failure judges as usual (fail open).
unblock_heal_already_fixed()
{
	local heal_file="${RUNTIME_DIR}/heal_issues.json" reissues_file="${RUNTIME_DIR}/heal_reissues.json"
	local result_file="${RUNTIME_DIR}/heal_already_fixed.json" candidate pr_json pr_number pr_base pr_sha owner item_created
	if [ "$(printf '%s' "${UNBLOCK_HEAL_ALREADY_FIXED_ENABLED:-true}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" = "false" ]; then
		unblock_log "item=${ITEM} op=heal_already_fixed outcome=judge status=disabled"
		return 1
	fi
	if [ ! -f "${SUPPORT_DIR}/scripts/workflow_failure_heal.py" ]; then
		unblock_log "item=${ITEM} op=heal_already_fixed outcome=judge status=support_missing"
		return 1
	fi
	if ! gh api -X GET --paginate "repos/${REPOSITORY}/issues" -F state=all -F labels=ai:workflow-heal -F per_page=100 \
		--jq '.[] | {number, state, state_reason, body: (.body // ""), author: (.user.login // ""), labels: [.labels[]?.name], pull_request: (.pull_request != null)}' 2>/dev/null \
		| jq -s --arg repository "${REPOSITORY}" 'map(. + {repository: $repository})' > "${heal_file}" 2>/dev/null \
		|| ! jq -e 'type == "array"' "${heal_file}" >/dev/null 2>&1; then
		unblock_log "item=${ITEM} op=heal_already_fixed outcome=judge status=heal_list_unavailable"
		return 1
	fi
	if ! gh api -X GET search/issues -f q="repo:${REPOSITORY} is:issue in:body \"Re-issued by the unblock judge from\"" \
		-f sort=created -f order=desc -f per_page=100 \
		--jq '[.items[]? | {number, state, state_reason, body: (.body // ""), author: (.user.login // ""), labels: [.labels[]?.name], pull_request: (.pull_request != null)}]' 2>/dev/null \
		| jq --arg repository "${REPOSITORY}" 'map(. + {repository: $repository})' > "${reissues_file}" 2>/dev/null \
		|| ! jq -e 'type == "array"' "${reissues_file}" >/dev/null 2>&1; then
		unblock_log "item=${ITEM} op=heal_already_fixed outcome=judge status=reissue_search_unavailable"
		return 1
	fi
	if ! unblock_py "${SUPPORT_DIR}/scripts/workflow_failure_heal.py" heal-already-fixed --item-json "${RUNTIME_DIR}/item.json" \
		--heal-issues-json "${heal_file}" --reissues-json "${reissues_file}" --pipeline-login "${UNBLOCK_LOGIN}" > "${result_file}" 2>/dev/null \
		|| ! jq -e '.status | type == "string"' "${result_file}" >/dev/null 2>&1; then
		unblock_log "item=${ITEM} op=heal_already_fixed outcome=judge status=check_failed"
		return 1
	fi
	if [ "$(jq -r '.status' "${result_file}")" != "candidates" ]; then
		unblock_log "item=${ITEM} op=heal_already_fixed outcome=judge status=$(jq -r '.reason // "none"' "${result_file}" | tr -cd 'a-z_' | cut -c1-40)"
		return 1
	fi
	# A fix that merged before this item was filed did not hold (a later
	# generation of the same failure): only a fix merged after it counts.
	item_created="$(jq -r '.created_at // ""' "${RUNTIME_DIR}/item.json" 2>/dev/null | tr -cd '0-9TZ:.+-' | cut -c1-40)"
	if [ -z "${item_created}" ]; then
		unblock_log "item=${ITEM} op=heal_already_fixed outcome=judge status=item_created_unknown"
		return 1
	fi
	owner="${REPOSITORY%%/*}"
	while read -r candidate; do
		[[ "${candidate}" =~ ^[1-9][0-9]*$ ]] || continue
		# One read per candidate (at most three): the sibling's own fix branch.
		pr_json="$(gh api -X GET "repos/${REPOSITORY}/pulls" -f state=closed -f head="${owner}:ai/issue-${candidate}" -f per_page=10 \
			--jq '[.[] | select(.merged_at != null and .head.ref == "ai/issue-'"${candidate}"'")] | sort_by(.merged_at) | last // empty' 2>/dev/null || true)"
		[ -n "${pr_json}" ] || continue
		pr_number="$(jq -r '.number // ""' <<< "${pr_json}" 2>/dev/null || true)"
		[[ "${pr_number}" =~ ^[1-9][0-9]*$ ]] || continue
		jq -e --arg created "${item_created}" '(.merged_at // "") > $created' <<< "${pr_json}" >/dev/null 2>&1 || continue
		pr_base="$(jq -r '.base.ref // ""' <<< "${pr_json}" | tr -cd 'A-Za-z0-9._/-' | cut -c1-100)"
		pr_sha="$(jq -r '.merge_commit_sha // ""' <<< "${pr_json}" | tr -cd '0-9a-f' | cut -c1-40)"
		# A trusted marker from an earlier run whose close failed: post it once only.
		if jq -e --arg login "${UNBLOCK_LOGIN}" --arg marker "<!-- ai:unblock-heal-already-fixed:v1 item=${ITEM} sibling=${candidate} pr=${pr_number} -->" \
			'any(.[]; (.user.login // "") == $login and ((.body // "") | sub("\\s+$"; "") | endswith($marker)))' "${RUNTIME_DIR}/item_comments.json" >/dev/null 2>&1; then
			:
		elif ! gh api "repos/${REPOSITORY}/issues/${ITEM}/comments" -f body="Closing as completed: the same failure was already fixed through #${candidate}, whose pull request #${pr_number} merged into \`${pr_base}\`${pr_sha:+ (\`${pr_sha}\`)}. The unblock judge used no round on this item.

<!-- ai:unblock-heal-already-fixed:v1 item=${ITEM} sibling=${candidate} pr=${pr_number} -->" >/dev/null 2>&1; then
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=heal_already_fixed outcome=skip reason=comment_failed sibling=${candidate} pr=${pr_number}"
			return 0
		fi
		if ! gh api -X PATCH "repos/${REPOSITORY}/issues/${ITEM}" -f state=closed -f state_reason=completed >/dev/null 2>&1; then
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=heal_already_fixed outcome=skip reason=close_failed sibling=${candidate} pr=${pr_number}"
			return 0
		fi
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=heal_already_fixed outcome=closed sibling=${candidate} pr=${pr_number}"
		return 0
	done < <(jq -r '.candidates[]?' "${result_file}")
	unblock_log "item=${ITEM} op=heal_already_fixed outcome=judge status=no_merged_pr"
	return 1
}

unblock_patch_comment()
{
	local comment_id="$1" body="$2"
	gh api -X PATCH "repos/${REPOSITORY}/issues/comments/${comment_id}" -f body="${body}" >/dev/null 2>&1
}

# Phase 6 (R4a, #9967): close a placeholder_retired-held ai:workflow-heal item
# whose failure did not come back (hold_recurrence.json says `close`). The
# close goes first: a failed close keeps the hold open for the next run, and
# only then is the hold comment marked done. Labels are left alone, as the
# poller's stale close does. No round and no model call.
unblock_hold_close_no_recurrence()
{
	local hold_id="$1" hold_kind="$2" hold_ref="$3" reason green evidence
	reason="$(jq -r '.reason // ""' "${RUNTIME_DIR}/hold_recurrence.json" 2>/dev/null | tr -cd 'a-z_' | cut -c1-40)"
	green="$(jq -r '.green_runs // 0' "${RUNTIME_DIR}/hold_recurrence.json" 2>/dev/null | tr -cd '0-9' | cut -c1-4)"
	[ -n "${green}" ] || green=0
	if ! gh api -X PATCH "repos/${REPOSITORY}/issues/${ITEM}" -f state=closed -f state_reason=completed >/dev/null 2>&1; then
		# Refresh the open hold, as the unmet/unknown branches do, so the scan
		# (keyed on the marker's updatedAt) waits UNBLOCK_JUDGE_RETRY_HOURS
		# before retrying the close.
		unblock_patch_comment "${hold_id}" "Waiting for $(unblock_hold_description "${hold_kind}" "${hold_ref}"). The failure this item tracks has not come back, but closing the item failed, so the unblock judge tries again later. This hold uses no round. Last checked $(unblock_now).

<!-- ai:unblock-wait:v1 item=${ITEM} hold=${hold_kind} ref=${hold_ref} -->" \
			|| unblock_log "item=${ITEM} op=hold hold=${hold_kind} ref=${hold_ref} outcome=skip reason=hold_refresh_failed"
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=hold hold=${hold_kind} ref=${hold_ref} outcome=skip reason=close_failed"
		return 0
	fi
	if [ "${reason}" = "source_closed_no_recurrence" ]; then
		evidence="its source item is closed and no new occurrence was reported"
	else
		evidence="the failing workflow concluded \`success\` on each of the ${green} newest completed push runs since the newest occurrence"
	fi
	unblock_patch_comment "${hold_id}" "Closed as completed: the failure this item tracks has not come back (${evidence}). The operator step behind \`${hold_ref}\` is no longer needed for it. If the failure comes back, the heal intake files the next generation; reopen this item to have it judged again. Set the \`UNBLOCK_PLACEHOLDER_RECURRENCE_CHECK_ENABLED\` repository variable to \`false\` to turn this off.

<!-- ai:unblock-wait:v1 item=${ITEM} hold=${hold_kind} ref=${hold_ref} done -->" \
		|| unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=hold hold=${hold_kind} ref=${hold_ref} outcome=warn reason=comment_failed"
	unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=hold hold=${hold_kind} ref=${hold_ref} outcome=impossible reason=no_recurrence green_runs=${green}"
	unblock_tg "DEBUG" "Unblock judge closed heal issue #${ITEM}: its failure has not come back (${REPOSITORY})."
	return 0
}

unblock_hours_since()
{
	python3 - "$1" "$(unblock_now)" <<'PY'
import datetime as dt, sys
def parse(v):
	t = dt.datetime.fromisoformat(v.replace("Z", "+00:00"))
	return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)
try:
	print(int((parse(sys.argv[2]) - parse(sys.argv[1])).total_seconds() // 3600))
except ValueError:
	print(0)
PY
}

# Re-reads a project-failed fallback's trusted state directly before a
# terminal label (ai:unblock-closed or the needs-human park) is applied.
# Returns 1, after logging, unless the project is still failed.
unblock_project_terminal_recheck()
{
	local recheck_op="$1" terminal_project_status
	if ! unblock_fetch_comments "${ITEM}" "${RUNTIME_DIR}/item_comments_terminal.json"; then
		unblock_log "item=${ITEM} kind=project op=${recheck_op} outcome=skip reason=project_state_terminal_recheck_unavailable"
		return 1
	fi
	if ! terminal_project_status="$(unblock_trusted_project_status "${RUNTIME_DIR}/item_comments_terminal.json" "${RUNTIME_DIR}/project_state_trusted.json")"; then
		unblock_log "item=${ITEM} kind=project op=${recheck_op} outcome=skip reason=project_state_terminal_unverified"
		return 1
	fi
	if [ "${terminal_project_status}" != "failed" ]; then
		unblock_log "item=${ITEM} kind=project op=${recheck_op} outcome=skip reason=project_state_changed_before_terminal_label status=$(printf '%s' "${terminal_project_status}" | tr -cd 'a-z_-' | cut -c1-40)"
		return 1
	fi
	return 0
}

# Validation-harness routing, Phase 3 (docs/plans/validation-failure-harness-routing-plan.md):
# send the `heal_report` op that scripts/unblock_actions.py plans for a
# harness-owned verdict, the reporter sequence of
# scripts/workflow_failure_heal_report.sh on the judge's already-read files.
# Returns 0 when dispatched, 2 when skipped (UNBLOCK_HEAL_SKIP_REASON set),
# 1 when a step failed. The OIDC token and the dispatch body are removed in
# every outcome and never printed. UNBLOCK_HEAL_UNAUTHENTICATED=true marks a
# report sent without an OIDC identity: the default intake still files it
# (WORKFLOW_HEAL_REQUIRE_REPORT_AUTH defaults to false), so the caller still
# posts the project hold, but pages a WARNING because an intake that requires
# report auth drops it.
UNBLOCK_HEAL_SKIP_REASON=""
UNBLOCK_HEAL_UNAUTHENTICATED=""
# Set only for a failure the caller's page must name (#10642: identity_unavailable).
UNBLOCK_HEAL_FAIL_REASON=""
unblock_send_heal_report()
{
	local ops_file="$1" idx="$2" issue label sendable heal_kind heal_label_shown heal_kind_suffix="" heal_change_file="" heal_py issue_json runs_json payload identity dispatch identity_status wrapper_sha="" run_url="" detail
	local -a wrap_args=()
	UNBLOCK_HEAL_SKIP_REASON=""
	UNBLOCK_HEAL_UNAUTHENTICATED=""
	UNBLOCK_HEAL_FAIL_REASON=""
	issue="$(jq -r ".ops[${idx}].issue // empty" "${ops_file}" 2>/dev/null)"
	label="$(jq -r ".ops[${idx}].label // empty" "${ops_file}" 2>/dev/null)"
	sendable="$(jq -r ".ops[${idx}].sendable // false" "${ops_file}" 2>/dev/null)"
	# #10642: `unblock_harness` is the label-less kind the planner sends for an
	# item with no label the heal intake accepts; any other kind is refused.
	heal_kind="$(jq -r ".ops[${idx}].kind // \"issue\"" "${ops_file}" 2>/dev/null)"
	[ -n "${heal_kind}" ] || heal_kind="issue"
	heal_label_shown="$(printf '%s' "${label}" | tr -cd 'A-Za-z0-9:._-' | cut -c1-80 | grep . || echo none)"
	heal_py="${SUPPORT_DIR}/scripts/workflow_failure_heal.py"
	# no_accepted_label first: the planner already pages for it, so a second
	# skip reason must not add another WARNING after the ops.
	if [ "${sendable}" != "true" ] || { [ "${heal_kind}" = "issue" ] && [ -z "${label}" ]; }; then
		UNBLOCK_HEAL_SKIP_REASON="no_accepted_label"
	elif [ "$(printf '%s' "${WORKFLOW_HEAL_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" = "false" ]; then
		UNBLOCK_HEAL_SKIP_REASON="workflow_heal_disabled"
	elif [ "${REPOSITORY}" = "${UNBLOCK_SOURCE_REPO}" ]; then
		UNBLOCK_HEAL_SKIP_REASON="self_repo"
	elif [ ! -f "${heal_py}" ] || [ -L "${heal_py}" ]; then
		UNBLOCK_HEAL_SKIP_REASON="helper_missing"
	elif ! [[ "${issue}" =~ ^[1-9][0-9]*$ ]]; then
		UNBLOCK_HEAL_SKIP_REASON="invalid_issue"
	elif [ "${heal_kind}" = "unblock_harness" ]; then
		# The intake keys this kind on the harness change text, so it must be there.
		if [ -z "$(jq -r ".ops[${idx}].harness_change // empty" "${ops_file}" 2>/dev/null | tr -d '[:space:]')" ]; then
			UNBLOCK_HEAL_SKIP_REASON="invalid_kind"
		fi
	elif [ "${heal_kind}" != "issue" ]; then
		UNBLOCK_HEAL_SKIP_REASON="invalid_kind"
	else
		# The labels the heal intake accepts (workflow_failure_heal.HUMAN_NEEDED_LABELS).
		case "${label}" in
			ai:needs-human|ai:check-triage-escalated|ai:destructive-blocked|ai:scope-blocked|ai:harness-broken|ai:resolver-escalated|ai:security-pass-failed) ;;
			*) UNBLOCK_HEAL_SKIP_REASON="label_not_accepted" ;;
		esac
	fi
	if [ -n "${UNBLOCK_HEAL_SKIP_REASON}" ]; then
		unblock_log "item=${ITEM} op=heal_report issue=$(printf '%s' "${issue}" | tr -cd '0-9' | cut -c1-20 | grep . || echo none) label=${heal_label_shown} outcome=skip reason=${UNBLOCK_HEAL_SKIP_REASON}"
		return 2
	fi
	if [ "${heal_kind}" = "unblock_harness" ]; then
		heal_kind_suffix=" kind=unblock_harness"
	fi
	issue_json="${RUNTIME_DIR}/item.json"
	if [ "${issue}" != "${ITEM}" ]; then
		issue_json="${RUNTIME_DIR}/heal_issue.json"
		if ! gh api "repos/${REPOSITORY}/issues/${issue}" > "${issue_json}" 2>/dev/null \
			|| ! jq -e '.number' "${issue_json}" >/dev/null 2>&1; then
			unblock_log "item=${ITEM} op=heal_report issue=${issue} label=${heal_label_shown} outcome=failed reason=issue_read_failed"
			return 1
		fi
	fi
	# A pull request: the intake binds an issue-kind report only to an issue
	# (kind_mismatch otherwise) and accepts unblock_judge.yml only as the
	# reporter of issue-kind reports, so the report would be dropped unfiled.
	if jq -e '.pull_request' "${issue_json}" >/dev/null 2>&1; then
		UNBLOCK_HEAL_SKIP_REASON="pull_request_item"
		unblock_log "item=${ITEM} op=heal_report issue=${issue} label=${heal_label_shown} outcome=skip reason=${UNBLOCK_HEAL_SKIP_REASON}"
		return 2
	fi
	# API hygiene (CLAUDE.md §15): the judge's other run reads
	# (unblock_select_run_log) fetch single runs by id; none lists runs. The
	# heal intake drops a report that names no run (#7424), and
	# build-issue-payload picks the project's failed validation runs from this
	# listing, so one listing per sent heal report. Fail open to no runs.
	# #11642: in a busy repository a long-held item's failed run falls out of
	# the newest 100. Only when this listing matches no failed run, the run ids
	# linked from the item's body and comments (this repository only, newest
	# first with the pipeline login's links newest, at most 10 candidates, ids
	# already listed skipped without a read) are read one by one, one attempt
	# each and at most 5 reads, and build-issue-payload runs again.
	# unblock_select_run_log reads only pipeline-authored links and keeps no
	# cache this op can reuse.
	runs_json="${RUNTIME_DIR}/heal_runs.json"
	if ! gh api --method GET "repos/${REPOSITORY}/actions/runs" -F per_page=100 > "${runs_json}" 2>/dev/null \
		|| ! jq -e 'type == "object"' "${runs_json}" >/dev/null 2>&1; then
		unblock_log "item=${ITEM} op=heal_report issue=${issue} label=${heal_label_shown} runs=unavailable"
		printf '{"workflow_runs":[]}' > "${runs_json}"
	fi
	# Release pin: consumer wrappers carry `uses: shubhodeep1/coding-workflows/...@<sha> # stable`.
	if [ -d "${TARGET_DIR}/.github/workflows" ]; then
		wrapper_sha="$(grep -rhoE "uses:[[:space:]]+${UNBLOCK_SOURCE_REPO}/\.github/workflows/[A-Za-z0-9_.-]+\.yml@[0-9a-fA-F]{40}" "${TARGET_DIR}/.github/workflows" 2>/dev/null \
			| sed -E 's/.*@//' | head -1 || true)"
	fi
	wrapper_sha="$(printf '%s' "${wrapper_sha}" | tr '[:upper:]' '[:lower:]')"
	[[ "${wrapper_sha}" =~ ^[0-9a-f]{40}$ ]] || wrapper_sha=""
	if [[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]+$ ]]; then
		run_url="${GITHUB_SERVER_URL:-https://github.com}/${REPOSITORY}/actions/runs/${GITHUB_RUN_ID}"
	fi
	payload="${RUNTIME_DIR}/heal_payload.json"
	identity="${RUNTIME_DIR}/heal_identity.jwt"
	dispatch="${RUNTIME_DIR}/heal_dispatch.json"
	# An interrupted run must not leave the OIDC token, the dispatch body or
	# the verdict's harness change text (#10642) behind.
	trap 'rm -f "${RUNTIME_DIR}/heal_identity.jwt" "${RUNTIME_DIR}/heal_dispatch.json" "${RUNTIME_DIR}/heal_harness_change.txt"' EXIT
	local -a heal_kind_args=(--kind issue --label "${label}")
	if [ "${heal_kind}" = "unblock_harness" ]; then
		# Model text from the verdict: a file path is passed, never the text itself.
		heal_change_file="${RUNTIME_DIR}/heal_harness_change.txt"
		jq -r ".ops[${idx}].harness_change // empty" "${ops_file}" > "${heal_change_file}" 2>/dev/null || : > "${heal_change_file}"
		heal_kind_args=(--kind unblock_harness --harness-change-file "${heal_change_file}")
	fi
	if ! unblock_py "${heal_py}" build-issue-payload --repo "${REPOSITORY}" "${heal_kind_args[@]}" \
		--issue-json "${issue_json}" --comments-json "${RUNTIME_DIR}/item_comments.json" --runs-json "${runs_json}" \
		--wrapper-sha "${wrapper_sha}" --reporter-run-url "${run_url}" --pipeline-login "${UNBLOCK_LOGIN:-}" \
		> "${payload}" 2>/dev/null; then
		[ -z "${heal_change_file}" ] || rm -f "${heal_change_file}"
		unblock_log "item=${ITEM} op=heal_report issue=${issue} label=${heal_label_shown} outcome=failed reason=build_failed"
		return 1
	fi
	# #11642: the listing matched no failed run; try the runs the item links.
	# select_failed_runs still decides (conclusion and title), so a linked URL
	# is never proof by itself. Every step fails open to runs_unavailable.
	if ! jq -e '((.run_refs // []) | length) > 0' "${payload}" >/dev/null 2>&1; then
		local linked_ids="" linked_id linked_fetched=0 linked_matched=0 linked_reads=0
		local linked_runs_file="${RUNTIME_DIR}/heal_linked_runs.json" linked_run_file="${RUNTIME_DIR}/heal_linked_run.json"
		# Up to 10 candidates: ids already in the listing are skipped without a
		# read, so they must not use up the 5-read budget below.
		linked_ids="$(unblock_py "${heal_py}" linked-run-ids --repo "${REPOSITORY}" --issue-json "${issue_json}" \
			--comments-json "${RUNTIME_DIR}/item_comments.json" --trusted-login "${UNBLOCK_LOGIN:-}" --limit 10 2>/dev/null | head -10 || true)"
		printf '[]' > "${linked_runs_file}"
		while IFS= read -r linked_id; do
			# Untrusted text: only a plain numeric id reaches the API path.
			[[ "${linked_id}" =~ ^[1-9][0-9]{0,19}$ ]] || continue
			# A listed run was already seen and did not match.
			if jq -e --arg id "${linked_id}" 'any((.workflow_runs // [])[]?; (.id | tostring) == $id)' "${runs_json}" >/dev/null 2>&1; then
				continue
			fi
			# One attempt (no gh_retry): the fallback stays at 5 calls or fewer.
			[ "${linked_reads}" -lt 5 ] || break
			linked_reads=$((linked_reads + 1))
			if ! gh api "repos/${REPOSITORY}/actions/runs/${linked_id}" > "${linked_run_file}" 2>/dev/null; then
				continue
			fi
			# Bind the answer to the requested id and to this repository; never a fork run.
			if ! jq -e --arg id "${linked_id}" --arg repo "${REPOSITORY}" \
				'type == "object" and ((.id | tostring) == $id) and (.repository.full_name == $repo) and (.head_repository.full_name == $repo)' \
				"${linked_run_file}" >/dev/null 2>&1; then
				continue
			fi
			if jq --slurpfile run "${linked_run_file}" '. + $run' "${linked_runs_file}" > "${linked_runs_file}.tmp" 2>/dev/null; then
				mv -f "${linked_runs_file}.tmp" "${linked_runs_file}"
				linked_fetched=$((linked_fetched + 1))
			fi
		done <<< "${linked_ids}"
		rm -f "${linked_run_file}" "${linked_runs_file}.tmp"
		if [ "${linked_fetched}" -gt 0 ]; then
			# A jq failure leaves heal_runs.json as it was.
			if jq --slurpfile linked "${linked_runs_file}" '.workflow_runs = ((.workflow_runs // []) + $linked[0])' "${runs_json}" > "${runs_json}.tmp" 2>/dev/null; then
				mv -f "${runs_json}.tmp" "${runs_json}"
			else
				rm -f "${runs_json}.tmp"
			fi
			if ! unblock_py "${heal_py}" build-issue-payload --repo "${REPOSITORY}" "${heal_kind_args[@]}" \
				--issue-json "${issue_json}" --comments-json "${RUNTIME_DIR}/item_comments.json" --runs-json "${runs_json}" \
				--wrapper-sha "${wrapper_sha}" --reporter-run-url "${run_url}" --pipeline-login "${UNBLOCK_LOGIN:-}" \
				> "${payload}" 2>/dev/null; then
				rm -f "${linked_runs_file}"
				[ -z "${heal_change_file}" ] || rm -f "${heal_change_file}"
				unblock_log "item=${ITEM} op=heal_report issue=${issue} label=${heal_label_shown} runs_fallback=linked fetched=${linked_fetched} matched=0"
				unblock_log "item=${ITEM} op=heal_report issue=${issue} label=${heal_label_shown} outcome=failed reason=build_failed"
				return 1
			fi
			linked_matched="$(jq -r '(.run_refs // []) | length' "${payload}" 2>/dev/null | tr -cd '0-9')"
			linked_matched="${linked_matched:-0}"
		fi
		rm -f "${linked_runs_file}"
		unblock_log "item=${ITEM} op=heal_report issue=${issue} label=${heal_label_shown} runs_fallback=linked fetched=${linked_fetched} matched=${linked_matched}"
	fi
	# The text is in the payload now; a later op must not read a stale copy.
	[ -z "${heal_change_file}" ] || rm -f "${heal_change_file}"
	# The intake skips a report that names no run without filing anything
	# (#7424), so a run-less report counts as failed: no hold, and a WARNING.
	if ! jq -e '((.run_refs // []) | length) > 0' "${payload}" >/dev/null 2>&1; then
		unblock_log "item=${ITEM} op=heal_report issue=${issue} label=${heal_label_shown} outcome=failed reason=runs_unavailable"
		return 1
	fi
	# The reporter's own pre-dispatch check (workflow_failure_heal_report.sh):
	# the intake drops a smoke fixture or its own workflow, so nothing to hold on.
	detail="$(unblock_py "${heal_py}" skip-reason --payload-json "${payload}" --self-repo "${REPOSITORY}" 2>/dev/null | head -1 | tr -cd 'a-z_' || true)"
	if [ -n "${detail}" ]; then
		UNBLOCK_HEAL_SKIP_REASON="${detail}"
		unblock_log "item=${ITEM} op=heal_report issue=${issue} label=${heal_label_shown} outcome=skip reason=${UNBLOCK_HEAL_SKIP_REASON}"
		return 2
	fi
	rm -f "${identity}" "${dispatch}"
	identity_status="$(unblock_py "${heal_py}" request-report-identity --out "${identity}" 2>/dev/null || echo "identity=absent reason=helper_failed")"
	identity_status="$(printf '%s' "${identity_status}" | head -1 | tr -cd 'A-Za-z0-9_=. -')"
	unblock_log "item=${ITEM} op=heal_report issue=${issue} label=${heal_label_shown} ${identity_status:-identity=absent reason=unknown}"
	wrap_args=(--payload-json "${payload}")
	if [ -s "${identity}" ]; then
		wrap_args+=(--report-identity-file "${identity}")
	elif [ "${heal_kind}" = "unblock_harness" ]; then
		# The intake files an unblock_harness report only with a verified
		# identity (#10642): without one it would be dropped, so page instead.
		rm -f "${identity}" "${dispatch}"
		UNBLOCK_HEAL_FAIL_REASON="identity_unavailable"
		unblock_log "item=${ITEM} op=heal_report issue=${issue} label=${heal_label_shown} outcome=failed reason=identity_unavailable kind=unblock_harness"
		return 1
	else
		UNBLOCK_HEAL_UNAUTHENTICATED="true"
	fi
	# The dispatch body embeds the OIDC token: keep it owner-only until removed.
	if ! ( umask 077; unblock_py "${heal_py}" wrap-dispatch "${wrap_args[@]}" > "${dispatch}" 2>/dev/null ); then
		rm -f "${identity}" "${dispatch}"
		unblock_log "item=${ITEM} op=heal_report issue=${issue} label=${heal_label_shown} outcome=failed reason=wrap_failed"
		return 1
	fi
	# One attempt: a repository_dispatch is a create, so it is never retried.
	if ! gh api -X POST "repos/${UNBLOCK_SOURCE_REPO}/dispatches" --input "${dispatch}" >/dev/null 2> "${RUNTIME_DIR}/heal_dispatch_error.txt"; then
		detail="$(head -c 200 "${RUNTIME_DIR}/heal_dispatch_error.txt" 2>/dev/null | tr '\n' ' ' | tr -cd '\040-\176' \
			| sed -E 's/gh[pousr]_[A-Za-z0-9_]{10,}/[redacted]/g; s/github_pat_[A-Za-z0-9_]{10,}/[redacted]/g; s/eyJ[A-Za-z0-9_-]{10,}(\.[A-Za-z0-9_-]*){0,2}/[redacted]/g')"
		rm -f "${identity}" "${dispatch}" "${RUNTIME_DIR}/heal_dispatch_error.txt"
		unblock_log "item=${ITEM} op=heal_report issue=${issue} label=${heal_label_shown} outcome=failed reason=dispatch_failed detail=${detail}"
		return 1
	fi
	rm -f "${identity}" "${dispatch}" "${RUNTIME_DIR}/heal_dispatch_error.txt"
	unblock_log "item=${ITEM} op=heal_report issue=${issue} label=${heal_label_shown} outcome=sent${heal_kind_suffix}"
	return 0
}

# Issue #11990: the oldest open follow-up the pipeline login filed for ITEM.
# Prints its number, or nothing when none is open; returns 1 when the listing
# failed (the caller then creates the issue, fail open).
# §14 audit: unblock_run_ops and the context build list no open issues by the
# pipeline login; the heal list (unblock_heal_already_fixed) is filtered to
# `ai:workflow-heal` with state=all, and the re-issue search matches only
# re-issue text on a lagging index. So this is one paginated listing per
# accept_with_followup verdict, and none on any other path. Its page count
# grows with the login's open-issue backlog, so at most 2000 records are read
# (`head` stops the listing); more returns 2 (truncated) and the caller
# creates the issue (fail open).
# Issue #12673: for a pull request item (ITEM_KIND=pr) the same listing also
# yields the review loop's open review-findings follow-up of the PR, so no
# extra call is made (the §14 audit above holds). review_apply_fixes.sh files
# it under the pipeline token with the title `Review findings the autofix
# editor cannot reach - PR #<n>` and the body line
# `<!-- AI_REVIEW_UNREACHABLE_FOLLOWUP pr=<n> -->`; both must match exactly,
# and one routed `pr_branch` (`<!-- AI_REVIEW_UNREACHABLE_ROUTE pr=<n>
# route=pr_branch ...`, a must-fix blocker held on the PR, #12533) is skipped.
# An unblock follow-up (marker or legacy first line, oldest) takes precedence;
# among findings issues the newest wins, as in review_apply_fixes.sh.
# Prints `<number>\t<unblock|review_findings>`, or nothing when none matched;
# the number also goes to followup_existing.txt and the kind to
# followup_existing_kind.txt.
unblock_followup_existing()
{
	local list_file="${RUNTIME_DIR}/followup_issues.json" found list_rc=0 found_number="" found_kind=""
	rm -f "${RUNTIME_DIR}/followup_existing_kind.txt" 2>/dev/null || true
	gh api -X GET --paginate "repos/${REPOSITORY}/issues" -F state=open -F creator="${UNBLOCK_LOGIN}" -F per_page=100 \
		--jq '.[] | {number, state, author: (.user.login // ""), title: (.title // ""), body: (.body // ""), pull_request: (.pull_request != null)} | @json' 2>/dev/null \
		| head -n 2001 | jq -s '.' > "${list_file}" 2>/dev/null || list_rc=1
	if jq -e 'type == "array" and length > 2000' "${list_file}" >/dev/null 2>&1; then
		return 2
	fi
	if [ "${list_rc}" -ne 0 ] || ! jq -e 'type == "array"' "${list_file}" >/dev/null 2>&1; then
		return 1
	fi
	if ! found="$(jq -r --arg login "${UNBLOCK_LOGIN}" --arg item "${ITEM}" --arg kind "${ITEM_KIND:-}" '
		("<!-- ai:unblock-followup:v1 item=" + $item + " -->") as $marker
		| ("Accepted with this follow-up by the unblock judge (#" + $item + ").") as $legacy
		| ("Review findings the autofix editor cannot reach - PR #" + $item) as $review_title
		| ("<!-- AI_REVIEW_UNREACHABLE_FOLLOWUP pr=" + $item + " -->") as $review_marker
		| ("<!-- AI_REVIEW_UNREACHABLE_ROUTE pr=" + $item + " route=pr_branch ") as $review_pr_branch
		| [.[] | select(type == "object")
			| select(.pull_request == false and .state == "open" and .author == $login)
			| select((.number | type) == "number")
			| ((.body // "") | if type == "string" then . else "" end | split("\n") | map(rtrimstr("\r"))) as $lines
			| {number, title: ((.title // "") | if type == "string" then . else "" end), lines: $lines}] as $own
		| ([$own[] | select((.lines | index([$marker])) != null or (.lines[0] // "") == $legacy) | .number] | min) as $unblock
		| (if $kind == "pr" then
			([$own[] | select(.title == $review_title)
				| select((.lines | index([$review_marker])) != null)
				| select(any(.lines[]; startswith($review_pr_branch)) | not)
				| .number] | max)
		else null end) as $review
		| if $unblock != null then "\($unblock)\tunblock"
		elif $review != null then "\($review)\treview_findings"
		else empty end' "${list_file}" 2>/dev/null)"; then
		return 1
	fi
	if [ -n "${found}" ]; then
		found_number="${found%%$'\t'*}"
		found_kind="${found#*$'\t'}"
		if ! [[ "${found_number}" =~ ^[1-9][0-9]*$ ]] || { [ "${found_kind}" != "unblock" ] && [ "${found_kind}" != "review_findings" ]; }; then
			return 1
		fi
	fi
	printf '%s\n' "${found_number}" > "${RUNTIME_DIR}/followup_existing.txt" 2>/dev/null || true
	if [ -n "${found_kind}" ]; then
		printf '%s\n' "${found_kind}" > "${RUNTIME_DIR}/followup_existing_kind.txt" 2>/dev/null || true
		printf '%s\t%s' "${found_number}" "${found_kind}"
	fi
}

# UNBLOCK_TARGET_REPO_GUARD: where the planned ops sent a guarded verdict's
# work. Derived from the planned heal_report op, never recomputed. Log only.
unblock_log_target_repo_guard()
{
	local ops_file="$1" verdict="$2" switch outcome="consumer" paths="none" reason
	case "${verdict}" in
		retry_budget|descope|reissue|accept_with_followup|operator_step) ;;
		*) return 0 ;;
	esac
	switch="$(printf '%s' "${UNBLOCK_JUDGE_TARGET_REPO_GUARD_ENABLED:-}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')"
	if [ -n "${switch}" ] && [ "${switch}" != "true" ]; then
		outcome="disabled"
	else
		reason="$(jq -r 'first(.ops[] | select(.op == "heal_report") | .reason) // ""' "${ops_file}" 2>/dev/null || true)"
		case "${reason}" in
			target_repo|backstop) outcome="harness" ;;
			mixed_harness_part) outcome="mixed" ;;
		esac
		if [ "${outcome}" != "consumer" ]; then
			paths="$(jq -r 'first(.ops[] | select(.op == "heal_report") | (.harness_paths // []) | join(",")) // ""' "${ops_file}" 2>/dev/null || true)"
			paths="$(printf '%s' "${paths}" | tr -cd 'A-Za-z0-9._/,-' | cut -c1-300)"
			[ -n "${paths}" ] || paths="none"
		fi
	fi
	echo "UNBLOCK_TARGET_REPO_GUARD item=${ITEM} verdict=${verdict} outcome=${outcome} paths=${paths}"
}

# Runs the operations of unblock_actions.py output, in order. A failed
# operation is logged and the rest still run, except a failed prerequisite
# must not close an item, and a failed close must not add the terminal label.
unblock_run_ops()
{
	local ops_file="$1" project_failed_guard="${2:-false}" count idx op issue number created body label close_failed="false" close_succeeded="false" ops_failed="false" unblock_removed_guard="" heal_sent="false" heal_skip_reason="" heal_fail_reason="" heal_rc=0 heal_planned="false" heal_warned="false" heal_unauth="false" own_pr_comment_failed="false" source_issue_op="false" source_issue_comment_failed="false" pr_close_succeeded="false"
	count="$(jq '.ops | length' "${ops_file}" 2>/dev/null || echo 0)"
	for ((idx = 0; idx < count; idx++)); do
		op="$(jq -r ".ops[${idx}].op" "${ops_file}")"
		issue="$(jq -r ".ops[${idx}].issue // empty" "${ops_file}")"
		# #11958: a re-issued or closed PR's own issue (comment + close). Its only
		# prerequisite is the PR close (which itself runs only after the
		# replacement exists); an unrelated later failure (a label write, a heal
		# report) must not leave the issue open for stall recovery to build again.
		source_issue_op="false"
		if [ "$(jq -r ".ops[${idx}].source_issue // false" "${ops_file}")" = "true" ]; then
			source_issue_op="true"
		fi
		if [ "${ops_failed}" = "true" ] && [ "${op}" != "close" ] && [ "${op}" != "telegram" ] \
			&& ! { [ "${source_issue_op}" = "true" ] && [ "${pr_close_succeeded}" = "true" ]; } \
			&& ! { [ "${op}" = "add_labels" ] && [ "${close_succeeded}" = "true" ] && [ "${ITEM_KIND}" = "pr" ] \
				&& jq -e '.ops[0].op == "comment" and .ops[1].op == "close" and .ops[3].op == "telegram" and ((.ops[3].text // "") | startswith("Unblock judge closed untrusted PR #"))' "${ops_file}" >/dev/null 2>&1; }; then
			if [ "${op}" = "heal_report" ]; then
				# A heal report skipped after an earlier failure still needs its page.
				heal_planned="true"
				if [ "$(jq -r ".ops[${idx}].sendable // false" "${ops_file}" 2>/dev/null)" = "true" ]; then
					heal_skip_reason="earlier_op_failed"
				else
					heal_skip_reason="no_accepted_label"
				fi
				unblock_log "item=${ITEM} op=heal_report issue=$(printf '%s' "${issue}" | tr -cd '0-9' | cut -c1-20 | grep . || echo none) label=$(jq -r ".ops[${idx}].label // empty" "${ops_file}" 2>/dev/null | tr -cd 'A-Za-z0-9:._-' | cut -c1-80 | grep . || echo none) outcome=skip reason=${heal_skip_reason}"
			elif [ "${op}" = "hold_request" ]; then
				unblock_log "item=${ITEM} op=hold_request issue=${issue} outcome=skip reason=earlier_op_failed"
			fi
			continue
		fi
		case "${op}" in
			comment)
				body="$(jq -r ".ops[${idx}].body" "${ops_file}")"
				if [ "$(jq -r ".ops[${idx}].created_ref // false" "${ops_file}")" = "true" ]; then
					# #10241: name the issue an earlier create_issue op made; no eval.
					if ! [[ "${created}" =~ ^[0-9]+$ ]]; then
						ops_failed="true"
						unblock_log "item=${ITEM} op=comment issue=${issue} outcome=skip reason=no_created_issue"
						continue
					fi
					local created_token="{created_issue}"
					body="${body//"${created_token}"/${created}}"
				fi
				if ! gh api "repos/${REPOSITORY}/issues/${issue}/comments" -f body="${body}" >/dev/null 2>&1; then
					# #10241 (G3): a failed "Superseded by" comment must not skip the
					# own PR's close that follows (the replacement already exists);
					# the run still reports the failure at the end.
					if [ "${source_issue_op}" = "true" ]; then
						# #11958: the source issue is still closed (no double build);
						# its close pages that no comment on it explains why.
						source_issue_comment_failed="true"
						# A comment-only plan (ai:orchestrator-managed issue) has no
						# source-issue close to page it, so page here.
						if ! jq -e '[.ops[] | select(.op == "close" and .source_issue == true)] | length > 0' "${ops_file}" >/dev/null 2>&1; then
							unblock_tg "WARNING" "Unblock judge handled PR #${ITEM}, but could not post the comment on its issue #${issue} that says why (and names any replacement); add it by hand (${REPOSITORY})."
						fi
					elif [ "$(jq -r ".ops[${idx}].created_ref // false" "${ops_file}")" = "true" ]; then
						own_pr_comment_failed="true"
					else
						ops_failed="true"
					fi
					unblock_log "item=${ITEM} op=comment issue=${issue} outcome=failed"
					if [ "${body}" = "/approved" ] && [ -n "${unblock_removed_guard}" ]; then
						# Keep a failed approval discoverable after its trigger label was cleared.
						if ! gh api -X POST "repos/${REPOSITORY}/issues/${issue}/labels" -f "labels[]=${unblock_removed_guard}" >/dev/null 2>&1; then
							unblock_log "item=${ITEM} op=restore_label issue=${issue} label=${unblock_removed_guard} outcome=failed"
							unblock_tg "CRITICAL" "Unblock judge could not restore ${unblock_removed_guard} on #${issue} after /approved failed (${REPOSITORY})."
						fi
					fi
				fi
				;;
			add_labels)
				while IFS= read -r label; do
					[ -n "${label}" ] || continue
					if [ "${close_failed}" = "true" ] && [ "${label}" = "ai:unblock-closed" ]; then
						continue
					fi
					if declare -F ensure_label_exists >/dev/null 2>&1; then
						ensure_label_exists "${label}" "${REPOSITORY}" >/dev/null 2>&1 || true
					fi
					if [ "${project_failed_guard}" = "true" ] && [ "${label}" = "ai:unblock-closed" ]; then
						unblock_project_terminal_recheck add_labels || return 1
					fi
					gh api -X POST "repos/${REPOSITORY}/issues/${issue}/labels" -f "labels[]=${label}" >/dev/null 2>&1 \
						|| { ops_failed="true"; unblock_log "item=${ITEM} op=add_labels issue=${issue} label=${label} outcome=failed"; }
				done < <(jq -r ".ops[${idx}].labels[]" "${ops_file}")
				;;
			remove_label)
				label="$(jq -r ".ops[${idx}].label" "${ops_file}")"
				if gh api -X DELETE "repos/${REPOSITORY}/issues/${issue}/labels/$(jq -rn --arg l "${label}" '$l | @uri')" >/dev/null 2> "${RUNTIME_DIR}/remove_label_error.txt"; then
					unblock_removed_guard="${label}"
				else
					if ! grep -q 'HTTP 404' "${RUNTIME_DIR}/remove_label_error.txt"; then
						ops_failed="true"
						unblock_log "item=${ITEM} op=remove_label issue=${issue} label=${label} outcome=failed"
					else
						unblock_removed_guard="${label}"
					fi
				fi
				;;
			create_issue)
				# Issue #11990: reuse an open follow-up of this item instead of
				# filing another one (UNBLOCK_FOLLOWUP_DEDUPE_ENABLED, default on).
				local followup_item="" followup_found="" followup_rc=0 followup_match="" followup_out="" followup_lookup_logged=""
				followup_item="$(jq -r ".ops[${idx}].followup_item // empty" "${ops_file}" 2>/dev/null || true)"
				if [[ "${followup_item}" =~ ^[1-9][0-9]*$ ]] && [ "${followup_item}" = "${ITEM}" ] \
					&& [[ "${UNBLOCK_LOGIN:-}" =~ ^[A-Za-z0-9][A-Za-z0-9-]*(\[bot\])?$ ]] \
					&& [ "$(printf '%s' "${UNBLOCK_FOLLOWUP_DEDUPE_ENABLED:-true}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" != "false" ]; then
					followup_out="$(unblock_followup_existing)" || followup_rc=$?
					# Issue #12673: `<number>\t<unblock|review_findings>`.
					followup_found="${followup_out%%$'\t'*}"
					followup_match="unblock"
					[ "${followup_out#*$'\t'}" = "review_findings" ] && followup_match="review_findings"
					# A follow-up routed to a project integration branch (#11795) keeps
					# its own issue: the branch readers read only an issue body, never a
					# comment, so the findings issue would plan it on the default branch.
					if [ "${followup_rc}" -eq 0 ] && [ "${followup_match}" = "review_findings" ] \
						&& jq -e --argjson i "${idx}" '(.ops[$i].body // "") | split("\n") | any(.[]; test("^\\s*(-\\s*)?(\\*\\*)?Integration branch:"))' "${ops_file}" >/dev/null 2>&1; then
						unblock_log "item=${ITEM} op=followup_lookup outcome=review_findings_skipped existing=${followup_found} reason=integration_branch"
						# One lookup, one followup_lookup line: no `outcome=none` after this.
						followup_lookup_logged="true"
						followup_found=""
						followup_match="unblock"
					fi
					if [ "${followup_rc}" -eq 0 ] && [ "${followup_match}" = "review_findings" ] && [[ "${followup_found}" =~ ^[1-9][0-9]*$ ]]; then
						# The PR's open review-findings follow-up takes the instructions.
						if gh api "repos/${REPOSITORY}/issues/${followup_found}/comments" \
							-f body="The unblock judge accepted #${ITEM} with a follow-up; these instructions are added to this open review-findings follow-up of the same pull request instead of filing another one.

$(jq -r ".ops[${idx}].body" "${ops_file}")" >/dev/null 2>&1; then
							# Nothing was created: no UNBLOCK_CREATED_ISSUES_FILE record.
							created="${followup_found}"
							unblock_log "item=${ITEM} op=create_issue outcome=followup_merged_into_existing existing=${followup_found}"
						else
							# No fallback create: that would file the duplicate this avoids.
							ops_failed="true"
							unblock_log "item=${ITEM} op=create_issue outcome=dedupe_comment_failed existing=${followup_found} match=review_findings"
						fi
						continue
					fi
					if [ "${followup_rc}" -eq 0 ]; then
						if [[ "${followup_found}" =~ ^[1-9][0-9]*$ ]]; then
							if gh api "repos/${REPOSITORY}/issues/${followup_found}/comments" \
								-f body="The unblock judge accepted #${ITEM} with a follow-up again after a new stop; these instructions are added to this follow-up instead of filing another one.

$(jq -r ".ops[${idx}].body" "${ops_file}")" >/dev/null 2>&1; then
								# Nothing was created: no UNBLOCK_CREATED_ISSUES_FILE record.
								created="${followup_found}"
								unblock_log "item=${ITEM} op=create_issue outcome=deduped existing=${followup_found}"
							else
								# No fallback create: that would file the duplicate this avoids.
								ops_failed="true"
								unblock_log "item=${ITEM} op=create_issue outcome=dedupe_comment_failed existing=${followup_found}"
							fi
							continue
						fi
						[ -n "${followup_lookup_logged}" ] || unblock_log "item=${ITEM} op=followup_lookup outcome=none"
					elif [ "${followup_rc}" -eq 2 ]; then
						unblock_log "item=${ITEM} op=followup_lookup outcome=truncated"
					else
						unblock_log "item=${ITEM} op=followup_lookup outcome=failed"
					fi
				elif [[ "${followup_item}" =~ ^[1-9][0-9]*$ ]] && [ "${followup_item}" = "${ITEM}" ] \
					&& [ "$(printf '%s' "${UNBLOCK_FOLLOWUP_DEDUPE_ENABLED:-true}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" != "false" ]; then
					# The pipeline login is unknown: the dedupe cannot run (fail open, create).
					unblock_log "item=${ITEM} op=followup_lookup outcome=failed reason=login_unknown"
				fi
				local -a create_args=(-f "title=$(jq -r ".ops[${idx}].title" "${ops_file}")" -f "body=$(jq -r ".ops[${idx}].body" "${ops_file}")")
				while IFS= read -r label; do
					[ -n "${label}" ] && create_args+=(-f "labels[]=${label}")
				done < <(jq -r ".ops[${idx}].labels[]" "${ops_file}")
				created="$(gh api "repos/${REPOSITORY}/issues" "${create_args[@]}" --jq '[.number, ([.labels[].name] | join(","))] | @tsv' 2>/dev/null || true)"
				local created_labels=""
				created_labels="${created#*$'\t'}"
				created="${created%%$'\t'*}"
				if ! [[ "${created}" =~ ^[0-9]+$ ]]; then
					ops_failed="true"
					unblock_log "item=${ITEM} op=create_issue outcome=failed"
					continue
				fi
				while IFS= read -r label; do
					[ -n "${label}" ] || continue
					if [[ ",${created_labels}," != *",${label},"* ]]; then
						ops_failed="true"
						unblock_log "item=${ITEM} op=create_issue outcome=labels_missing issue=${created}"
						break
					fi
				done < <(jq -r ".ops[${idx}].labels[]" "${ops_file}")
				[ "${ops_failed}" != "true" ] || continue
				# Opt-in record of created issue numbers (default unset: no-op); the
				# conflict resolver's host-only re-issue names the replacement with it.
				if [ -n "${UNBLOCK_CREATED_ISSUES_FILE:-}" ]; then
					printf '%s\n' "${created}" >> "${UNBLOCK_CREATED_ISSUES_FILE}" 2>/dev/null || true
				fi
				number="$(jq -r ".ops[${idx}].wait_on // empty" "${ops_file}")"
				if [[ "${number}" =~ ^[0-9]+$ ]]; then
					gh api "repos/${REPOSITORY}/issues/${number}/comments" \
						-f body="Waiting for fix-up #${created} to merge; the unblock judge resumes this item afterwards.

<!-- ai:unblock-wait:v1 item=${number} fixup=${created} -->" >/dev/null 2>&1 \
						|| {
							ops_failed="true"
							unblock_log "item=${ITEM} op=wait_marker outcome=failed fixup=${created}"
							# Without the parent marker, a later verdict could create another fix-up.
							gh api -X PATCH "repos/${REPOSITORY}/issues/${created}" -f state=closed -f state_reason=not_planned >/dev/null 2>&1 \
								|| unblock_log "item=${ITEM} op=orphan_fixup_close outcome=failed fixup=${created}"
						}
				fi
				;;
			edit_files_touched)
				jq -r '.body // ""' "${RUNTIME_DIR}/item.json" > "${RUNTIME_DIR}/item_body.txt"
				jq -c ".ops[${idx}].paths" "${ops_file}" > "${RUNTIME_DIR}/override_paths.json"
				if unblock_py - "${RUNTIME_DIR}/item_body.txt" "${RUNTIME_DIR}/override_paths.json" "${SUPPORT_DIR}/scripts" > "${RUNTIME_DIR}/item_body_new.txt" <<'PY'
import json, sys
body = open(sys.argv[1], encoding="utf-8").read().rstrip("\n")
paths = json.load(open(sys.argv[2], encoding="utf-8"))
lines = body.split("\n")
# Issue #10689: edit the block extract_files_touched reads (fenced keys are
# skipped; the first block after the unfenced plan-grant marker wins). Without
# the guard module, fall back to the unmasked scan.
try:
	sys.path.insert(0, sys.argv[3])
	from files_touched_scope_guard import _files_touched_fence_mask
	fenced = _files_touched_fence_mask(lines)
except Exception as exc:
	# Fail open, but say so: a fenced example key may then be the one edited.
	sys.stderr.write(f"warning: edit_files_touched fence mask unavailable ({type(exc).__name__}); falling back to the unmasked scan (#10689)\n")
	fenced = [False] * len(lines)
starts = [0]
for marker_idx, marker_line in enumerate(lines):
	if not fenced[marker_idx] and marker_line.strip() == "<!-- ai:pipeline-plan-grant:v1 -->":
		starts = [marker_idx + 1, 0]
		break
key_indexes = [idx for start in starts for idx in range(start, len(lines))
	if not fenced[idx] and lines[idx].strip() in ("files_touched:", "- files_touched:")]
for idx in key_indexes[:1]:
	raw = lines[idx]
	base = len(raw) - len(raw.lstrip(" "))
	end = idx + 1
	indent = base + 2
	existing = set()
	# A bare key's list may sit flush with the key (files_touched_scope_guard.py
	# extract_files_touched); new entries then join it at that indent.
	flush_allowed = raw.strip() == "files_touched:"
	flush = None
	for pos in range(idx + 1, len(lines)):
		candidate = lines[pos]
		if not candidate.strip():
			if existing:
				break
			continue
		cand_indent = len(candidate) - len(candidate.lstrip(" "))
		if flush is None:
			flush = flush_allowed and cand_indent == base
		if (cand_indent != base if flush else cand_indent <= base) or not candidate.strip().startswith("- "):
			break
		indent = cand_indent
		existing.add(candidate.strip()[2:].strip())
		end = pos + 1
	new = [" " * indent + "- " + path for path in paths if path not in existing]
	lines[end:end] = new
	print("\n".join(lines))
	break
else:
	print("\n".join(lines + ["", "files_touched:"] + ["  - " + path for path in paths]))
PY
				then
					gh api -X PATCH "repos/${REPOSITORY}/issues/${issue}" -f body="$(cat "${RUNTIME_DIR}/item_body_new.txt")" >/dev/null 2>&1 \
						|| { ops_failed="true"; unblock_log "item=${ITEM} op=edit_files_touched outcome=failed"; }
				else
					ops_failed="true"
					unblock_log "item=${ITEM} op=edit_files_touched outcome=failed"
				fi
				;;
			operator_step)
				jq -c ".ops[${idx}].steps" "${ops_file}" > "${RUNTIME_DIR}/operator_steps.json"
				unblock_py "${SUPPORT_DIR}/scripts/operator_step_issue.py" upsert --repo "${REPOSITORY}" \
					--key "$(jq -r ".ops[${idx}].key" "${ops_file}")" --source "$(jq -r ".ops[${idx}].source" "${ops_file}")" \
					--steps-file "${RUNTIME_DIR}/operator_steps.json" >/dev/null 2>&1 \
					|| { ops_failed="true"; unblock_log "item=${ITEM} op=operator_step outcome=failed"; }
				;;
			auto_decision)
				jq -c "{decisions: [.ops[${idx}].decision]}" "${ops_file}" > "${RUNTIME_DIR}/decisions.json"
				if unblock_py "${SUPPORT_DIR}/scripts/auto_decisions.py" render --comments-file "${RUNTIME_DIR}/item_comments.json" \
					--decisions-file "${RUNTIME_DIR}/decisions.json" --source "unblock judge" > "${RUNTIME_DIR}/ad.json" 2>/dev/null; then
					body="$(jq -r '.body' "${RUNTIME_DIR}/ad.json")"
					number="$(jq -r '.comment_id // empty' "${RUNTIME_DIR}/ad.json")"
					if [[ "${number}" =~ ^[0-9]+$ ]]; then
						unblock_patch_comment "${number}" "${body}" || { ops_failed="true"; unblock_log "item=${ITEM} op=auto_decision outcome=failed"; }
					else
						gh api "repos/${REPOSITORY}/issues/${issue}/comments" -f body="${body}" >/dev/null 2>&1 \
							|| { ops_failed="true"; unblock_log "item=${ITEM} op=auto_decision outcome=failed"; }
					fi
				else
					ops_failed="true"
					unblock_log "item=${ITEM} op=auto_decision outcome=failed"
				fi
				;;
			close)
				# #11958: the close of a re-issued or closed PR's own issue runs only
				# after the PR close succeeded, whatever failed after it, and logs
				# its outcome.
				if [ "${source_issue_op}" = "true" ] && [ "${pr_close_succeeded}" != "true" ]; then
					unblock_log "item=${ITEM} op=close issue=${issue} outcome=skip reason=prerequisite_failed"
					unblock_log "item=${ITEM} op=source_issue_close issue=${issue} outcome=skip reason=prerequisite_failed"
					continue
				fi
				if [ "${source_issue_op}" != "true" ] && [ "${ops_failed}" = "true" ] && ! { [ "${ITEM_KIND}" = "pr" ] \
					&& jq -e '.ops[0].op == "comment" and .ops[1].op == "close" and .ops[3].op == "telegram" and ((.ops[3].text // "") | startswith("Unblock judge closed untrusted PR #"))' "${ops_file}" >/dev/null 2>&1; }; then
					unblock_log "item=${ITEM} op=close issue=${issue} outcome=skip reason=prerequisite_failed"
					continue
				fi
				if [ "${source_issue_op}" = "true" ]; then
					# Never undo the replacement or the PR close: a failed issue close
					# is logged, paged once and reported as actuation_failed.
					if gh api -X PATCH "repos/${REPOSITORY}/issues/${issue}" -f state=closed -f state_reason=not_planned >/dev/null 2>&1; then
						# A `close` verdict creates nothing, so `created` is still unset here (set -u).
						if [[ "${created:-}" =~ ^[0-9]+$ ]]; then
							unblock_log "item=${ITEM} op=source_issue_close issue=${issue} outcome=closed reason=superseded"
						else
							unblock_log "item=${ITEM} op=source_issue_close issue=${issue} outcome=closed reason=pr_closed"
						fi
						if [ "${source_issue_comment_failed}" = "true" ]; then
							unblock_tg "WARNING" "Unblock judge closed issue #${issue} of PR #${ITEM}, but could not post the comment that says why (and names any replacement); add it by hand (${REPOSITORY})."
						fi
					else
						ops_failed="true"
						unblock_log "item=${ITEM} op=source_issue_close issue=${issue} outcome=failed reason=close_failed"
						# One page for both failures: the comment-failure branch leaves
						# paging to this close whenever a source-issue close op exists.
						if [ "${source_issue_comment_failed}" = "true" ]; then
							unblock_tg "WARNING" "Unblock judge handled PR #${ITEM}, but could not close its issue #${issue}; it is still open and needs closing by hand. The comment that says why (and names any replacement) is missing too; add it before closing (${REPOSITORY})."
						else
							unblock_tg "WARNING" "Unblock judge handled PR #${ITEM}, but could not close its issue #${issue}; it is still open and needs closing by hand (${REPOSITORY})."
						fi
					fi
					continue
				fi
				if [ "$(jq -r ".ops[${idx}].pr" "${ops_file}")" = "true" ]; then
					gh api -X PATCH "repos/${REPOSITORY}/pulls/${issue}" -f state=closed >/dev/null 2>&1 \
						&& close_succeeded="true" && pr_close_succeeded="true" \
						|| { close_failed="true"; ops_failed="true"; unblock_log "item=${ITEM} op=close issue=${issue} outcome=failed"; }
					if [ "${close_failed}" != "true" ] && [ "${issue}" != "${ITEM}" ] && [[ "${created}" =~ ^[0-9]+$ ]]; then
						# #10241 (G3): a re-issue retired the issue's own open PR.
						unblock_log "item=${ITEM} op=reissue outcome=own_pr_closed pr=${issue} new=${created}"
					fi
				else
					gh api -X PATCH "repos/${REPOSITORY}/issues/${issue}" -f state=closed -f state_reason=not_planned >/dev/null 2>&1 \
						&& close_succeeded="true" \
						|| { close_failed="true"; ops_failed="true"; unblock_log "item=${ITEM} op=close issue=${issue} outcome=failed"; }
				fi
				;;
			needs_human)
				# Plan item 4a (D6): every round is spent, so park the item in the
				# needs-human digest; it stays open and never gets ai:unblock-closed.
				local -a park_args=(needs-human park --repo "${REPOSITORY}" --item "${issue}"
					--kind "$(jq -r ".ops[${idx}].kind" "${ops_file}")" --stop "$(jq -r ".ops[${idx}].stop" "${ops_file}")"
					--reason "$(jq -r ".ops[${idx}].reason" "${ops_file}")" --link "${UNBLOCK_VERDICT_URL:-}" --trusted-login "${UNBLOCK_LOGIN}")
				if [ "${issue}" = "${ITEM}" ] && jq -e 'index("ai:needs-human") != null' "${RUNTIME_DIR}/labels.json" >/dev/null 2>&1; then
					park_args+=(--item-labeled)
				fi
				if [ "${project_failed_guard}" = "true" ] && [ "${issue}" = "${ITEM}" ]; then
					# Same late-resume guard as ai:unblock-closed: the poller may have
					# resumed the project after the earlier recheck, and parking adds
					# ai:needs-human, which would leave the resumed project blocked.
					if declare -F ensure_label_exists >/dev/null 2>&1; then
						ensure_label_exists "ai:needs-human" "${REPOSITORY}" >/dev/null 2>&1 || true
					fi
					unblock_project_terminal_recheck needs_human || return 1
				fi
				if unblock_py "${SUPPORT_DIR}/scripts/operator_step_issue.py" "${park_args[@]}" > "${RUNTIME_DIR}/needs_human_park.json"; then
					# P6b: every successful park that lists the item may page, but the
					# persisted claim keeps it to one attempt per parking.
					local park_alert_parking=""
					park_alert_parking="$(jq -r '.parking // empty' "${RUNTIME_DIR}/needs_human_park.json" 2>/dev/null || true)"
					if [ -n "${park_alert_parking}" ]; then
						unblock_needs_human_alert "${issue}" "${park_alert_parking}" "Unblock judge parked #${issue} ($(jq -r ".ops[${idx}].kind" "${ops_file}"), $(jq -r ".ops[${idx}].stop" "${ops_file}"), $(jq -r ".ops[${idx}].reason" "${ops_file}")) in needs-human digest #$(jq -r '.issue // "?"' "${RUNTIME_DIR}/needs_human_park.json"); a person must decide (${REPOSITORY})."
					fi
				else
					ops_failed="true"
					unblock_log "item=${ITEM} op=needs_human issue=${issue} outcome=failed"
				fi
				;;
			dispatch_review)
				number="$(jq -r ".ops[${idx}].pr" "${ops_file}")"
				local review_workflow="ai-review.yml"
				[ "${REPOSITORY}" = "${UNBLOCK_SOURCE_REPO}" ] && review_workflow="internal-review.yml"
				gh workflow run "${review_workflow}" -R "${REPOSITORY}" -f pr_number="${number}" >/dev/null 2>&1 \
					|| { ops_failed="true"; unblock_log "item=${ITEM} op=dispatch_review pr=${number} outcome=failed"; }
				;;
			heal_report)
				heal_planned="true"
				heal_rc=0
				unblock_send_heal_report "${ops_file}" "${idx}" || heal_rc=$?
				if [ "${heal_rc}" -eq 0 ]; then
					heal_sent="true"
					[ "${UNBLOCK_HEAL_UNAUTHENTICATED}" = "true" ] && heal_unauth="true"
				elif [ "${heal_rc}" -eq 2 ]; then
					heal_skip_reason="${UNBLOCK_HEAL_SKIP_REASON}"
				else
					ops_failed="true"
					heal_fail_reason="${UNBLOCK_HEAL_FAIL_REASON}"
				fi
				;;
			hold_request)
				# No hold without a sent report: nothing would ship the fix it waits for.
				if [ "${heal_sent}" != "true" ]; then
					unblock_log "item=${ITEM} op=hold_request issue=${issue} outcome=skip reason=no_heal_report"
					continue
				fi
				if ! [[ "${issue}" =~ ^[1-9][0-9]*$ ]]; then
					ops_failed="true"
					unblock_log "item=${ITEM} op=hold_request issue=$(printf '%s' "${issue}" | tr -cd '0-9' | cut -c1-20 | grep . || echo none) outcome=failed reason=invalid_issue"
					continue
				fi
				body="$(jq -r ".ops[${idx}].body" "${ops_file}")"
				if gh api "repos/${REPOSITORY}/issues/${issue}/comments" -f body="${body}" >/dev/null 2>&1; then
					unblock_log "item=${ITEM} op=hold_request issue=${issue} outcome=posted"
				else
					ops_failed="true"
					unblock_log "item=${ITEM} op=hold_request issue=${issue} outcome=failed"
				fi
				;;
			telegram)
				if [ "${ops_failed}" = "true" ] && [ "${close_succeeded}" != "true" ]; then
					if [ "${ITEM_KIND}" = "project" ] && [ "$(jq -r ".ops[${idx}].level" "${ops_file}")" = "CRITICAL" ]; then
						unblock_tg "CRITICAL" "Unblock judge could not complete closure of project #${ITEM}; inspect the failed operation in the workflow log (${REPOSITORY})."
					elif [ "${ITEM_KIND}" = "issue" ] && [ "$(jq -r ".ops[${idx}].level" "${ops_file}")" = "CRITICAL" ] \
						&& jq -e 'index("ai:security") != null' "${RUNTIME_DIR}/labels.json" >/dev/null 2>&1; then
						# A failed terminal-label write cannot hide an unresolved finding.
						unblock_tg "CRITICAL" "$(jq -r ".ops[${idx}].text" "${ops_file}") (${REPOSITORY})"
					elif [ "${ITEM_KIND}" = "pr" ] && jq -e '.ops[0].op == "comment" and .ops[1].op == "close" and .ops[3].op == "telegram" and ((.ops[3].text // "") | startswith("Unblock judge closed untrusted PR #"))' "${ops_file}" >/dev/null 2>&1; then
						# The untrusted-PR close (unblock_actions.py) reports at DEBUG when it
						# lands; a failed close leaves the PR open, which needs a person.
						unblock_tg "WARNING" "Unblock judge could not close untrusted PR #${ITEM}; a write failed (${REPOSITORY})."
					elif [[ "${ITEM_KIND}" =~ ^(issue|project|pr)$ ]] && jq -e '.ops[0].op == "operator_step" and .ops[2].op == "telegram" and ((.ops[2].text // "") | startswith("Operator handoff for #"))' "${ops_file}" >/dev/null 2>&1; then
						# #11213: the no_code_change handoff is planned for every item
						# kind, so this page covers projects and pull requests too.
						# Protected-path handoff (#7060): the verdict is already recorded,
						# so a failed write is not retried; the WARNING is the only page.
						# A handoff after a merged fix-up (#7287) keeps its wait open and
						# is retried by the next run.
						if jq -e '.ops[2].handoff_retry == true' "${ops_file}" >/dev/null 2>&1; then
							unblock_tg "WARNING" "Operator handoff for #${ITEM} after fix-up merge is incomplete: a write failed; the next judge run retries it; the item stays blocked (${REPOSITORY})."
						else
							unblock_tg "WARNING" "Operator handoff for #${ITEM} is incomplete: a write failed and the verdict will not be retried; the item stays blocked (${REPOSITORY})."
						fi
					elif jq -e ".ops[${idx}].text // \"\" | contains(\"has no escalation label for a heal report\")" "${ops_file}" >/dev/null 2>&1; then
						# The planner's own no-label WARNING names the real cause; keep it.
						heal_warned="true"
						unblock_tg "WARNING" "$(jq -r ".ops[${idx}].text" "${ops_file}") (${REPOSITORY})"
					elif jq -e 'any(.ops[]; .op == "heal_report")' "${ops_file}" >/dev/null 2>&1; then
						# Harness routing: the verdict is already recorded, so this is the only page.
						heal_warned="true"
						if [ "${heal_sent}" = "true" ]; then
							unblock_tg "WARNING" "Unblock judge sent the harness heal report for #${ITEM}, but a later write (such as the project hold request) failed; the item stays blocked (${REPOSITORY})."
						elif [ "${heal_fail_reason}" = "identity_unavailable" ]; then
							# #10642: nothing was written; the OIDC report identity is missing.
							unblock_tg "WARNING" "Unblock judge could not send the harness heal report for #${ITEM}; no OIDC report identity was available (identity_unavailable), so check the workflow's id-token permission; the item stays blocked (${REPOSITORY})."
						else
							unblock_tg "WARNING" "Unblock judge could not send the harness heal report for #${ITEM}; a write failed and the item stays blocked (${REPOSITORY})."
						fi
					fi
					continue
				fi
				if [ "${heal_sent}" != "true" ] && [ -n "${heal_skip_reason}" ] && [ "${heal_skip_reason}" != "no_accepted_label" ] \
					&& jq -e ".ops[${idx}].text // \"\" | startswith(\"Unblock judge routed #\")" "${ops_file}" >/dev/null 2>&1; then
					# The planned DEBUG says a report was sent; it was not, so a person must act.
					heal_warned="true"
					if [ "${heal_skip_reason}" = "workflow_heal_disabled" ]; then
						unblock_tg "WARNING" "Unblock judge found #${ITEM} harness-owned, but WORKFLOW_HEAL_ENABLED=false, so no heal report was sent; a person must file the harness change (${REPOSITORY})."
					else
						unblock_tg "WARNING" "Unblock judge found #${ITEM} harness-owned, but no heal report was sent (${heal_skip_reason}); a person must file the harness change (${REPOSITORY})."
					fi
					continue
				fi
				if [ "${heal_unauth}" = "true" ] \
					&& jq -e ".ops[${idx}].text // \"\" | startswith(\"Unblock judge routed #\")" "${ops_file}" >/dev/null 2>&1; then
					heal_warned="true"
					unblock_tg "WARNING" "Unblock judge sent the harness heal report for #${ITEM} without a report identity; a heal intake that requires report authentication drops it, so check that the heal issue was filed (${REPOSITORY})."
					continue
				fi
				unblock_tg "$(jq -r ".ops[${idx}].level" "${ops_file}")" "$(jq -r ".ops[${idx}].text" "${ops_file}") (${REPOSITORY})"
				;;
			*)
				unblock_log "item=${ITEM} op=${op} outcome=skip reason=unknown_op"
				;;
		esac
	done
	# A mixed route plans no telegram op of its own, so a report that was not
	# sent (skipped or failed) would otherwise page nobody.
	if [ "${heal_planned}" = "true" ] && [ "${heal_sent}" != "true" ] && [ "${heal_warned}" != "true" ] \
		&& [ "${heal_skip_reason}" != "no_accepted_label" ]; then
		if [ "${heal_skip_reason}" = "workflow_heal_disabled" ]; then
			unblock_tg "WARNING" "Unblock judge found a harness-owned part in #${ITEM}, but WORKFLOW_HEAL_ENABLED=false, so no heal report was sent; a person must file the harness change (${REPOSITORY})."
		elif [ -n "${heal_skip_reason}" ]; then
			unblock_tg "WARNING" "Unblock judge found a harness-owned part in #${ITEM}, but no heal report was sent (${heal_skip_reason}); a person must file the harness change (${REPOSITORY})."
		elif [ "${heal_fail_reason}" = "identity_unavailable" ]; then
			# #10642: same page as the harness-only route; the OIDC report identity is missing.
			unblock_tg "WARNING" "Unblock judge could not send the harness heal report for #${ITEM}; no OIDC report identity was available (identity_unavailable), so check the workflow's id-token permission (${REPOSITORY})."
		else
			unblock_tg "WARNING" "Unblock judge could not send the harness heal report for #${ITEM}; a person must file the harness change (${REPOSITORY})."
		fi
	elif [ "${heal_unauth}" = "true" ] && [ "${heal_warned}" != "true" ]; then
		unblock_tg "WARNING" "Unblock judge sent the harness heal report for #${ITEM} without a report identity; a heal intake that requires report authentication drops it, so check that the heal issue was filed (${REPOSITORY})."
	fi
	[ "${ops_failed}" != "true" ] && [ "${own_pr_comment_failed}" != "true" ] && [ "${source_issue_comment_failed}" != "true" ]
}

# Normalised evidence for the fingerprint: the block's reason line and, for a
# pull request, its failing checks. Run ids, SHAs and long numbers are dropped
# so the same failure keeps the same fingerprint across runs.
unblock_evidence()
{
	unblock_py - "${RUNTIME_DIR}/item_comments.json" "${UNBLOCK_LOGIN}" "${RUNTIME_DIR}/failing_checks.json" "${ITEM_KIND}" "${ITEM}" "${RUNTIME_DIR}/linked_pr.json" <<'PY'
import json, re, sys
comments = json.load(open(sys.argv[1], encoding="utf-8"))
login, kind, item = sys.argv[2], sys.argv[4], sys.argv[5]
try:
	checks = json.load(open(sys.argv[3], encoding="utf-8"))
except (OSError, ValueError):
	checks = []
# Issue #10149: an issue's open ai/issue-<n> pull request (unblock_linked_open_pr).
try:
	linked_pr = json.load(open(sys.argv[6], encoding="utf-8"))
except (OSError, ValueError, IndexError):
	linked_pr = {}
def norm(text):
	text = re.sub(r"https?://\S+", "", text)
	text = re.sub(r"\b[0-9a-f]{7,40}\b", "", text)
	text = re.sub(r"\b\d{6,}\b", "", text)
	return " ".join(text.split())[:300]
reason = ""
for comment in reversed(comments if isinstance(comments, list) else []):
	body = str(comment.get("body") or "")
	if (comment.get("user") or {}).get("login") != login or "ai:unblock" in body or "ORCHESTRATOR_STATE" in body:
		continue
	first = next((line for line in body.splitlines() if line.strip()), "")
	reason = norm(first.lstrip("#").strip())
	if reason:
		break
evidence = {"reason": reason or "no pipeline comment"}
if kind == "pr":
	evidence["pr"] = item
	if isinstance(checks, list) and checks:
		evidence["checks"] = sorted({str(name) for name in checks if name})[:30]
# Without an open pull request the key is left out, so existing fingerprints
# do not change.
if kind == "issue" and isinstance(linked_pr, dict) and type(linked_pr.get("number")) is int and linked_pr["number"] > 0:
	evidence["linked_pr"] = linked_pr["number"]
print(json.dumps(evidence))
PY
}

# Issue #11754: the judge prompt section for `base_delivered`, appended by
# unblock_ask_model only when unblock_base_commits offered the verdict.
UNBLOCK_BASE_DELIVERED_PROMPT_NOTE='This item also offers the verdict `base_delivered` (it is in `allowed`). The context has `base_commits`: the linked pull request could not be merged because the conflict resolver stopped on its current head, and these are the base-branch commits since the merge base that touch the files both sides changed.
- Choose `base_delivered` only when one of those commits already delivers the open pull request'"'"'s goal, so keeping both sides would do the work twice.
- Set `delivered_by` to {"pr": <number>}, a `pr` listed in `base_commits.commits`.
- Set `acceptance` to one entry per acceptance item of the issue body (1 to 20): {"item": "<the item>", "status": "delivered", "evidence": "<where the base delivers it: commit, file, what it does>"}, each text under 300 characters.
- When you are unsure about any item, give it another status (for example `partial` or `unverifiable`) or pick another verdict: the pipeline refuses a claim that is not fully delivered and keeps the current path.
- The pipeline only posts your comparison and holds the item for a person. It never closes the issue or the pull request.
Output for this verdict: {"verdict": "base_delivered", "reason": "<why>", "delivered_by": {"pr": <number>}, "acceptance": [{"item": "...", "status": "delivered", "evidence": "..."}]}'

# Issue #11754: base-delivered evidence for a merge-conflict hand-over.
#
# unblock_base_delivered_gate: for an issue item stopped at needs-human whose
# open linked PR (linked_pr.json) carries a trusted
# ai:merge-conflict-handover:v1 marker for its current head (posted by the
# review-blocked judge after a conflict-resolver stop on that head), write
# RUNTIME_DIR/base_delivered_handover.json {pr, head, base, kind} and return 0.
# Anything else (switch UNBLOCK_BASE_DELIVERED_ENABLED=false, another kind or
# stop, no linked PR, a read failure, no marker, an untrusted author, another
# head) returns 1 and today's path runs. Trusted authors: UNBLOCK_LOGIN and
# the Actions bot (the review-blocked judge's author rule).
unblock_base_delivered_gate()
{
	local pr="" head="" base="" comments="${RUNTIME_DIR}/base_delivered_pr_comments.json" found="" reason=""
	rm -f "${RUNTIME_DIR}/base_delivered_handover.json" 2>/dev/null || true
	[ "${ITEM_KIND:-}" = "issue" ] && [ "${ITEM_STOP:-}" = "needs-human" ] || return 1
	if ! unblock_hold_switch_on "${UNBLOCK_BASE_DELIVERED_ENABLED:-true}"; then
		reason="disabled"
	else
		pr="$(jq -r '.number // "" | tostring' "${RUNTIME_DIR}/linked_pr.json" 2>/dev/null || true)"
		head="$(jq -r '.head_sha // "" | tostring' "${RUNTIME_DIR}/linked_pr.json" 2>/dev/null || true)"
		base="$(jq -r '.base_ref // "" | tostring' "${RUNTIME_DIR}/linked_pr.json" 2>/dev/null || true)"
		if ! [[ "${pr}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${head}" =~ ^[0-9a-f]{40}$ ]]; then
			reason="no_linked_pr"
		elif ! [[ "${base}" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$ ]] || [[ "${base}" == *..* ]]; then
			reason="base_invalid"
		else
			# GitHub API audit (CLAUDE.md §14): the other comment reads here are
			# the item's own comments, the tracking issue's comments and the
			# fix-up comments; none of them covers the linked PR's thread, which
			# holds the hand-over marker. One paginated read, only for a
			# needs-human issue with an open linked PR; fails open (no offer).
			if ! unblock_fetch_comments "${pr}" "${comments}"; then
				reason="comments_unavailable"
			else
				found="$(jq -r --arg login "${UNBLOCK_LOGIN:-}" --arg pr "${pr}" '
					[.[] | select(type == "object" and (.body | type) == "string")
						| select(((.user.login // "") as $a | ($login != "" and $a == $login) or $a == "github-actions[bot]"))
						| .body
						| capture("<!-- ai:merge-conflict-handover:v1 pr=(?<pr>[0-9]+) head=(?<head>[0-9a-f]{40}) base=(?<base>[A-Za-z0-9._/-]+) kind=(?<kind>no_progress|exhausted) -->")?
						| select(.pr == $pr)]
					| last // empty | .head + " " + .kind' "${comments}" 2>/dev/null || true)"
				if [ -z "${found}" ]; then
					reason="no_handover"
				elif [ "${found%% *}" != "${head}" ]; then
					reason="head_mismatch"
				fi
			fi
		fi
	fi
	if [ -n "${reason}" ]; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=base_delivered outcome=not_offered reason=${reason}"
		return 1
	fi
	jq -cn --argjson pr "${pr}" --arg head "${head}" --arg base "${base}" --arg kind "${found##* }" \
		'{pr: $pr, head: $head, base: $base, kind: $kind}' > "${RUNTIME_DIR}/base_delivered_handover.json" 2>/dev/null || return 1
	return 0
}

# unblock_base_delivered_held (issue #11754): a `base_delivered` verdict holds
# the issue for a person. scripts/unblock_scan.py skips a parked item only
# when its newest trusted verdict is `close`, so it dispatches this item again
# after --marker-hours. Return 0 (the caller keeps the hold: no gate, no
# fetch, no decide, no model, so neither a run-starting verdict nor the
# terminal close, which with the digest off closes the issue) only while all
# of these hold:
#   - the issue is at stop needs-human;
#   - its newest trusted ai:unblock:v1 marker is `base_delivered` recorded at
#     stop needs-human;
#   - that verdict comment's pipeline-written "Linked pull request: #<n> at
#     head `<sha>`." line names the open linked PR (linked_pr.json, so call
#     this after unblock_linked_open_pr) and its current head.
# A new push (another head), a closed or merged PR, or a verdict comment
# without that line ends the hold, so the judge takes the item on today's
# path (the new head's own hand-over included). Reads only
# item_comments.json and linked_pr.json (no API call). A person also lifts
# the hold by clearing ai:needs-human.
unblock_base_delivered_held()
{
	local held_pr="" held_head=""
	[ "${ITEM_KIND:-}" = "issue" ] && [ "${ITEM_STOP:-}" = "needs-human" ] && [ -n "${UNBLOCK_LOGIN:-}" ] || return 1
	held_pr="$(jq -r '.number // "" | tostring' "${RUNTIME_DIR}/linked_pr.json" 2>/dev/null || true)"
	held_head="$(jq -r '.head_sha // "" | tostring' "${RUNTIME_DIR}/linked_pr.json" 2>/dev/null || true)"
	[[ "${held_pr}" =~ ^[1-9][0-9]*$ ]] && [[ "${held_head}" =~ ^[0-9a-f]{40}$ ]] || return 1
	jq -e --arg login "${UNBLOCK_LOGIN}" --arg item "${ITEM}" --arg pr "${held_pr}" --arg head "${held_head}" '
		[.[] | select(type == "object" and (.user.login // "") == $login)
			| ((.body // "") | split("\n") | map(rtrimstr("\r"))) as $lines
			| {at: (.created_at // ""), last: ($lines | map(select(test("\\S"))) | last // ""),
				judged: ([$lines[] | capture("^Linked pull request: #(?<pr>[1-9][0-9]*) at head `(?<head>[0-9a-f]{40})`\\.$")] | last // {})}
			| select(.last | startswith("<!-- ai:unblock:v1 item=" + $item + " "))]
		| sort_by(.at) | last // empty
		| (.last | test(" stop=needs-human ")) and (.last | test(" verdict=base_delivered "))
			and (.judged.pr // "") == $pr and (.judged.head // "") == $head' "${RUNTIME_DIR}/item_comments.json" >/dev/null 2>&1
}

# unblock_base_commits: after the gate passed, the commits on the base branch
# since the merge base that touch the files both sides changed, from local
# git in the scratch bare repository RUNTIME_DIR/hold-git (two fetches with
# unblock_hold_git_fetch, depth UNBLOCK_BASE_DELIVERED_FETCH_DEPTH, default
# 300; no API call per commit). Writes RUNTIME_DIR/base_commits.json
# {status, base_ref, head_sha, merge_base, paths[], commits[{sha, pr|null,
# title, paths[]}]}; every failure (fetch, timeout, shallow history without a
# merge base, no shared path) gives {status: unavailable, reason} and
# returns 1. Commit subjects are untrusted: the PR number comes from a
# trailing `(#N)` and the title is stripped of control characters,
# backticks and comment delimiters and cut to 200 characters.
unblock_base_commits()
{
	local out="${RUNTIME_DIR}/base_commits.json" handover="${RUNTIME_DIR}/base_delivered_handover.json"
	local git_dir="${RUNTIME_DIR}/hold-git" remote="" base="" head="" depth="" mb="" reason="" commits="0" paths="0"
	local head_paths="${RUNTIME_DIR}/base_commits_head_paths" base_paths="${RUNTIME_DIR}/base_commits_base_paths"
	local shared="${RUNTIME_DIR}/base_commits_paths" log_file="${RUNTIME_DIR}/base_commits_log"
	local -a path_args=()
	local path_entry=""
	printf '{"status":"unavailable","reason":"not_run"}\n' > "${out}"
	base="$(jq -r '.base // ""' "${handover}" 2>/dev/null || true)"
	head="$(jq -r '.head // ""' "${handover}" 2>/dev/null || true)"
	depth="${UNBLOCK_BASE_DELIVERED_FETCH_DEPTH:-300}"
	if ! [[ "${depth}" =~ ^[0-9]{1,5}$ ]] || [ "$(( 10#${depth} ))" -lt 1 ]; then
		depth=300
	fi
	depth="$(( 10#${depth} ))"
	remote="${MOCK_UNBLOCK_HOLD_GIT_REMOTE:-${GITHUB_SERVER_URL:-https://github.com}/${REPOSITORY}.git}"
	if ! [[ "${base}" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$ ]] || [[ "${base}" == *..* ]] || ! [[ "${head}" =~ ^[0-9a-f]{40}$ ]]; then
		reason="handover_invalid"
	elif ! { [ -d "${git_dir}" ] || git init --bare -q "${git_dir}" >/dev/null 2>&1; }; then
		reason="git_init_failed"
	elif ! UNBLOCK_HOLD_FETCH_REFSPEC="+refs/heads/${base}:refs/remotes/origin/${base}" \
		unblock_hold_git_fetch "${git_dir}" "${remote}" "--depth=${depth}"; then
		reason="fetch_failed"
	elif ! UNBLOCK_HOLD_FETCH_REFSPEC="${head}" unblock_hold_git_fetch "${git_dir}" "${remote}" "--depth=${depth}"; then
		reason="fetch_failed"
	elif ! mb="$(timeout 60 git --git-dir="${git_dir}" merge-base "${head}" "refs/remotes/origin/${base}" 2>/dev/null)" \
		|| ! [[ "${mb}" =~ ^[0-9a-f]{40}$ ]]; then
		reason="no_merge_base"
	elif ! timeout 60 git --git-dir="${git_dir}" diff --name-only -z "${mb}" "${head}" -- > "${head_paths}" 2>/dev/null \
		|| ! timeout 60 git --git-dir="${git_dir}" diff --name-only -z "${mb}" "refs/remotes/origin/${base}" -- > "${base_paths}" 2>/dev/null; then
		reason="diff_failed"
	else
		unblock_py - "${head_paths}" "${base_paths}" "${shared}" <<'PY' 2>/dev/null || reason="diff_failed"
import sys
head_file, base_file, out_file = sys.argv[1:4]
def names(path):
    with open(path, "rb") as handle:
        return [name.decode("utf-8", "replace") for name in handle.read().split(b"\0") if name]
base_set = set(names(base_file))
shared = [name for name in names(head_file) if name in base_set and "\n" not in name][:50]
with open(out_file, "w", encoding="utf-8") as handle:
    handle.write("\0".join(shared))
PY
		if [ -z "${reason}" ]; then
			while IFS= read -r -d '' path_entry || [ -n "${path_entry:-}" ]; do
				[ -n "${path_entry}" ] && path_args+=("${path_entry}")
				path_entry=""
			done < "${shared}"
			if [ "${#path_args[@]}" -eq 0 ]; then
				reason="no_shared_paths"
			elif ! timeout 60 git -c core.quotePath=false --literal-pathspecs --git-dir="${git_dir}" log --name-only --format='%x1e%H%x09%s' -n 20 \
				"${mb}..refs/remotes/origin/${base}" -- "${path_args[@]}" > "${log_file}" 2>/dev/null; then
				reason="log_failed"
			elif ! unblock_py - "${log_file}" "${shared}" "${out}" "${base}" "${head}" "${mb}" <<'PY' 2>/dev/null; then
import json
import re
import sys
log_file, shared_file, out_file, base, head, merge_base = sys.argv[1:7]
with open(shared_file, encoding="utf-8") as handle:
    paths = [name for name in handle.read().split("\0") if name]
with open(log_file, encoding="utf-8", errors="replace") as handle:
    raw = handle.read()
def clean_title(text):
    text = re.sub(r"[\x00-\x1f\x7f]", "", text).replace("`", "'")
    while "<!--" in text or "-->" in text:
        text = text.replace("<!--", "").replace("-->", "")
    return " ".join(text.split())[:200]
commits = []
for record in raw.split("\x1e")[1:]:
    lines = record.split("\n")
    sha, _, subject = lines[0].partition("\t")
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        continue
    match = re.search(r"\(#([1-9][0-9]{0,9})\)\s*$", subject)
    title = subject[:match.start()] if match else subject
    touched = [line for line in lines[1:] if line.strip() and line in paths][:50]
    commits.append({"sha": sha, "pr": int(match.group(1)) if match else None, "title": clean_title(title), "paths": touched})
status = "ok" if commits else "unavailable"
result = {"status": status, "base_ref": base, "head_sha": head, "merge_base": merge_base, "paths": paths, "commits": commits}
if not commits:
    result["reason"] = "no_base_commits"
with open(out_file, "w", encoding="utf-8") as handle:
    json.dump(result, handle, ensure_ascii=True)
PY
				reason="parse_failed"
			fi
		fi
	fi
	if [ -n "${reason}" ]; then
		jq -cn --arg reason "${reason}" '{status: "unavailable", reason: $reason}' > "${out}" 2>/dev/null \
			|| printf '{"status":"unavailable"}\n' > "${out}"
	fi
	commits="$(jq -r '(.commits // []) | length' "${out}" 2>/dev/null || echo 0)"
	paths="$(jq -r '(.paths // []) | length' "${out}" 2>/dev/null || echo 0)"
	if jq -e '.status == "ok"' "${out}" >/dev/null 2>&1; then
		unblock_log "item=${ITEM} op=base_commits outcome=ok commits=${commits} paths=${paths} reason=read"
		return 0
	fi
	[ -n "${reason}" ] || reason="$(jq -r '.reason // "unavailable"' "${out}" 2>/dev/null | tr -cd 'a-z_' | cut -c1-40)"
	unblock_log "item=${ITEM} op=base_commits outcome=unavailable commits=0 paths=${paths} reason=${reason:-unavailable}"
	return 1
}

# unblock_linked_open_pr (issue #10149, re-implementation of #9546): for an
# issue item, find its open pull request on this repository's own
# ai/issue-<n> branch and write {number, head_ref, head_sha, base_ref,
# updated_at, gate_state} (the last two: issue #10641; gate_state is the
# head's required-check state) to linked_pr.json ({} when there is none, the read fails, or the switch
# UNBLOCK_JUDGE_LINKED_PR_ENABLED is false). The judge then sees the work in
# progress instead of re-implementing it from the default branch.
# GitHub API audit (CLAUDE.md §14): the only other `pulls?head=` reads here
# (unblock_fixup_delivered_close, unblock_heal_already_fixed) ask for
# state=closed pull requests of fix-up branches, so they cannot answer this.
# One read per issue item; fails open to {}.
unblock_linked_open_pr()
{
	local out="${RUNTIME_DIR}/linked_pr.json" pulls_json="" found="" number="" outcome="none"
	echo '{}' > "${out}"
	if [ "${ITEM_KIND}" != "issue" ]; then
		return 0
	fi
	if [ "$(printf '%s' "${UNBLOCK_JUDGE_LINKED_PR_ENABLED:-true}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" = "false" ]; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=linked_pr_lookup outcome=disabled pr="
		return 0
	fi
	if ! pulls_json="$(gh api -X GET "repos/${REPOSITORY}/pulls" -f state=open -f head="${REPOSITORY%%/*}:ai/issue-${ITEM}" -f per_page=5 2>/dev/null)" \
		|| ! jq -e 'type == "array"' <<< "${pulls_json}" >/dev/null 2>&1; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=linked_pr_lookup outcome=unavailable pr="
		return 0
	fi
	# Only this repository's own branch counts: a fork's pull request never matches.
	found="$(jq -c --arg ref "ai/issue-${ITEM}" --arg repo "${REPOSITORY}" '
		[.[] | select(type == "object" and (.state // "open") == "open" and (.head.ref // "") == $ref
			and ((.head.repo.full_name // "") | ascii_downcase) == ($repo | ascii_downcase))]
		| first // empty
		| {number: .number,
			head_ref: ((.head.ref // "") | tostring | gsub("[^A-Za-z0-9._/-]"; "") | .[0:100]),
			head_sha: ((.head.sha // "") | tostring | gsub("[^0-9a-f]"; "") | .[0:40]),
			base_ref: ((.base.ref // "") | tostring | gsub("[^A-Za-z0-9._/-]"; "") | .[0:100]),
			updated_at: ((.updated_at // "") | tostring | gsub("[^0-9A-Za-z:.+-]"; "") | .[0:40] | if . == "" then null else . end)}' <<< "${pulls_json}" 2>/dev/null || true)"
	if [ -n "${found}" ]; then
		number="$(jq -r '.number // "" | tostring' <<< "${found}" 2>/dev/null || true)"
	fi
	# Issue #10641: the head's required-check state, so the judge sees a red PR
	# instead of ruling "no PR diff". Same classification as
	# _stall_open_pr_progress_state in orchestrate_poll_process.sh: the names in
	# ORCH_FINAL_MERGE_REQUIRED_CHECKS (default CI, lint, ..., "*" = every
	# check, "" = none) plus the `review / gate` check-run always (see
	# scripts/pr_checks_lib.sh; no `review/gate` commit status exists); per
	# name the newest run (highest id, then started_at): failure -> failure,
	# timed_out/action_required/startup_failure -> error, success/neutral/
	# skipped -> success, not completed -> pending, else unknown; the worst
	# wins, and no required check-run at all is absent. A failed `review / gate`
	# that is the only red check is dropped when a newer `ai-review/head-gate`
	# success by UNBLOCK_LOGIN supersedes it (#9212). §14 audit: the pulls list
	# above carries no check data; one unfiltered check-runs read
	# (filter=latest, one page of 100), only when a PR was found with a 40-hex
	# head SHA, plus one statuses read only on the lone-failed-gate path. A
	# failed read or a body without a check_runs array gives "unknown" (fail
	# open) and is logged as op=linked_pr_gate outcome=read_failed.
	if [[ "${number}" =~ ^[1-9][0-9]*$ ]]; then
		local head_sha_gate="" checks_json="" gate_state="unknown" gate_read="skipped" gate_runs="null" gate_statuses="" gate_done=""
		head_sha_gate="$(jq -r '.head_sha // ""' <<< "${found}" 2>/dev/null || true)"
		if [[ "${head_sha_gate}" =~ ^[0-9a-f]{40}$ ]]; then
			gate_read="read_failed"
			if checks_json="$(gh api -X GET "repos/${REPOSITORY}/commits/${head_sha_gate}/check-runs" -f filter=latest -f per_page=100 2>/dev/null)" \
				&& jq -e 'type == "object" and ((.check_runs // null) | type) == "array"' <<< "${checks_json}" >/dev/null 2>&1; then
				gate_read="ok"
				gate_runs="$(jq -c --arg req "${ORCH_FINAL_MERGE_REQUIRED_CHECKS-${ORCH_FINAL_MERGE_REQUIRED_CHECKS_DEFAULT:-CI,lint,Integration PR readiness check,Lint plan-archival completeness,Lint PR body for auto-close keywords against orchestrator-tracking issues,pr-body-lint,review / gate,quick / static-checks}}" '
					def st: if ((.status // "") | tostring) != "completed" then "pending"
						else ((.conclusion // "") | tostring) as $c
						| if $c == "success" or $c == "neutral" or $c == "skipped" then "success"
							elif $c == "failure" then "failure"
							elif $c == "timed_out" or $c == "action_required" or $c == "startup_failure" then "error"
							else "unknown" end
						end;
					($req | gsub("^\\s+|\\s+$"; "")) as $mode
					| ($req | split(",") | map(gsub("^\\s+|\\s+$"; "")) | map(select(length > 0))) as $names
					| [.check_runs[]
						| select(type == "object" and ((.name // null) | type) == "string")
						| select(.name as $n | $n == "review / gate" or $mode == "*" or any($names[]; . == $n))]
					| group_by(.name)
					| map(max_by([(.id // 0), (.started_at // "")]) | {name: .name, state: st, completed_at: ((.completed_at // "") | tostring)})' <<< "${checks_json}" 2>/dev/null || echo "null")"
				[ -n "${gate_runs}" ] || gate_runs="null"
				if jq -e 'type == "array"
					and any(.[]; .name == "review / gate" and (.state == "failure" or .state == "error"))
					and (any(.[]; .name != "review / gate" and (.state == "failure" or .state == "error")) | not)' <<< "${gate_runs}" >/dev/null 2>&1; then
					gate_done="$(jq -r '[.[] | select(.name == "review / gate")][0].completed_at // ""' <<< "${gate_runs}" 2>/dev/null || true)"
					if [ -n "${UNBLOCK_LOGIN:-}" ] && [ -n "${gate_done}" ] \
						&& gate_statuses="$(gh api -X GET "repos/${REPOSITORY}/commits/${head_sha_gate}/statuses" -f per_page=100 2>/dev/null)" \
						&& jq -e --arg sha "${head_sha_gate}" --arg login "${UNBLOCK_LOGIN}" --arg failed_at "${gate_done}" '
							type == "array"
							and ([.[] | select(type == "object" and .context == "ai-review/head-gate")] as $s
								| ($s | length) > 0
								and (($s | max_by([(.created_at // ""), (.id // 0)])) as $st
									| $st.state == "success"
									and ((($st.url // "") | tostring) | endswith("/statuses/" + $sha))
									and ((($st.creator.login? // "") | tostring) == $login)
									and ((try ([($st.created_at | fromdateiso8601), ($failed_at | fromdateiso8601)]) catch null) as $ts
										| $ts != null and $ts[0] > $ts[1])))' <<< "${gate_statuses}" >/dev/null 2>&1; then
						gate_runs="$(jq -c 'map(if .name == "review / gate" then .state = "success" else . end)' <<< "${gate_runs}" 2>/dev/null || printf '%s' "${gate_runs}")"
					fi
				fi
				gate_state="$(jq -r '
					if type != "array" then "unknown"
					elif length == 0 then "absent"
					else [.[].state] as $s
						| if any($s[]; . == "failure") then "failure"
							elif any($s[]; . == "error") then "error"
							elif any($s[]; . == "pending") then "pending"
							elif all($s[]; . == "success") then "success"
							else "unknown" end
					end' <<< "${gate_runs}" 2>/dev/null || echo "unknown")"
			fi
		fi
		case "${gate_state}" in
			failure|error|pending|success|absent|unknown) ;;
			*) gate_state="unknown" ;;
		esac
		found="$(jq -c --arg gate "${gate_state}" '. + {gate_state: $gate}' <<< "${found}" 2>/dev/null || printf '%s' "${found}")"
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=linked_pr_gate outcome=${gate_read} pr=${number} gate=${gate_state}"
	fi
	if [[ "${number}" =~ ^[1-9][0-9]*$ ]] && jq -e '(.number | type) == "number"' <<< "${found}" >/dev/null 2>&1; then
		printf '%s\n' "${found}" > "${out}"
		outcome="found"
	else
		number=""
	fi
	unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=linked_pr_lookup outcome=${outcome} pr=${number}"
	return 0
}

# Item/comments/check-runs and the optional run-log read do not include Actions
# artifact metadata. Only a destructive override needs these three reads.
unblock_rejection_snapshot()
{
	local artifact_id rejection_run_id rejection_artifact_file="${RUNTIME_DIR}/rejection_artifact.json"
	rm -f "${RUNTIME_DIR}/rejected_deletions.json"
	rejection_run_id="$(jq -r 'if .status == "ok" and (.run | type) == "string" then .run else empty end' "${RUNTIME_DIR}/rejection.json")"
	if ! [[ "${rejection_run_id}" =~ ^[1-9][0-9]*$ ]]; then
		unblock_log "item=${ITEM} op=rejection_snapshot outcome=failed reason=rejection_run_unbound"
		return 1
	fi
	if ! gh api "repos/${REPOSITORY}/actions/runs/${rejection_run_id}/artifacts?per_page=100" > "${RUNTIME_DIR}/rejection_artifacts.json" 2>/dev/null; then
		unblock_log "item=${ITEM} op=rejection_snapshot outcome=failed reason=artifact_list_unavailable"
		return 1
	fi
	if ! jq -e --arg name "destructive-rejection-issue-${ITEM}" --argjson run "${rejection_run_id}" '
		[.artifacts[]? | select(.name == $name and .expired == false and .workflow_run.id == $run)]
		| sort_by(.created_at) | last // empty
	' "${RUNTIME_DIR}/rejection_artifacts.json" > "${rejection_artifact_file}" 2>/dev/null; then
		unblock_log "item=${ITEM} op=rejection_snapshot outcome=failed reason=artifact_missing"
		return 1
	fi
	artifact_id="$(jq -r '.id' "${rejection_artifact_file}")"
	rejection_run_id="$(jq -r '.workflow_run.id' "${rejection_artifact_file}")"
	if ! [[ "${artifact_id}" =~ ^[1-9][0-9]*$ && "${rejection_run_id}" =~ ^[1-9][0-9]*$ ]] \
		|| ! gh api "repos/${REPOSITORY}/actions/runs/${rejection_run_id}" > "${RUNTIME_DIR}/rejection_run.json" 2>/dev/null \
		|| ! gh api "repos/${REPOSITORY}/actions/artifacts/${artifact_id}/zip" > "${RUNTIME_DIR}/rejection.zip" 2>/dev/null \
		|| ! unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" rejection-snapshot \
			--run-file "${RUNTIME_DIR}/rejection_run.json" --artifact-file "${rejection_artifact_file}" \
			--zip-file "${RUNTIME_DIR}/rejection.zip" --item "${ITEM}" --repo "${REPOSITORY}" \
			> "${RUNTIME_DIR}/rejected_deletions.json"; then
		rm -f "${RUNTIME_DIR}/rejected_deletions.json"
		unblock_log "item=${ITEM} op=rejection_snapshot outcome=failed reason=unverified"
		return 1
	fi
}

# An automation-path latch set by an older guard (Q54). Re-run today's guard on
# the paths the newest trusted rejection names; when it grants every one, post
# the re-grant marker and the stop's resume command instead of asking the
# judge. The implementation run checks the grant again before it commits.
# Returns 0 when it acted (this run ends), 1 to let the judge decide.
# UNBLOCK_REGRANT_RESULT is `regranted` or `failed` after a 0 return, so a
# caller can tell a completed resume from a failed actuation (#7287).
unblock_try_regrant()
{
	UNBLOCK_REGRANT_RESULT=""
	local rejection_file="${RUNTIME_DIR}/automation_rejection.json" grant_file="${RUNTIME_DIR}/automation_grant.json"
	local staged_file="${RUNTIME_DIR}/automation_staged.txt" ops_file="${RUNTIME_DIR}/regrant_ops.json" run_id reason guard_rc
	if [ "${UNBLOCK_JUDGE_REGRANT_ENABLED:-true}" != "true" ]; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=regrant outcome=skip reason=disabled"
		return 1
	fi
	if ! unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" automation-rejection --item "${ITEM}" \
		--comments-file "${RUNTIME_DIR}/item_comments.json" --trusted-login "${UNBLOCK_LOGIN}" > "${rejection_file}" 2>/dev/null; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=regrant outcome=skip reason=rejection_unreadable"
		return 1
	fi
	if [ "$(jq -r '.status // ""' "${rejection_file}" 2>/dev/null)" != "ok" ]; then
		reason="$(jq -r '.reason // "unknown"' "${rejection_file}" 2>/dev/null | tr -cd 'a-z_' | cut -c1-40)"
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=regrant outcome=skip reason=${reason:-unknown}"
		return 1
	fi
	run_id="$(jq -r '.run' "${rejection_file}")"
	if ! [[ "${run_id}" =~ ^[0-9]+$ ]] || ! jq -r '.paths[]' "${rejection_file}" > "${staged_file}" 2>/dev/null; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=regrant outcome=skip reason=rejection_unreadable"
		return 1
	fi
	# --origin-repo (Q82): a re-grant re-checks a re-issue's source chain too
	# (one gh api read per source issue, at most 8).
	if ! unblock_py "${SUPPORT_DIR}/scripts/files_touched_scope_guard.py" --emit-automation-grant "${grant_file}" \
		--issue-meta-file "${RUNTIME_DIR}/item.json" --pipeline-login "${UNBLOCK_LOGIN}" \
		--origin-repo "${REPOSITORY}" >/dev/null 2>&1; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=regrant run=${run_id} outcome=skip reason=grant_unavailable"
		return 1
	fi
	unblock_py "${SUPPORT_DIR}/scripts/files_touched_scope_guard.py" --check-automation-paths \
		--automation-grant-file "${grant_file}" --staged-file "${staged_file}" \
		--allow-workflow-edits "${ALLOW_WORKFLOW_EDITS:-false}" --issue-number "${ITEM}" >/dev/null 2>&1
	guard_rc=$?
	if [ "${guard_rc}" -ne 0 ]; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=regrant run=${run_id} outcome=skip reason=still_denied rc=${guard_rc}"
		return 1
	fi
	if ! unblock_py "${SUPPORT_DIR}/scripts/unblock_actions.py" regrant --context-file "${RUNTIME_DIR}/context.json" \
		--rejection-file "${rejection_file}" > "${ops_file}" || ! unblock_run_ops "${ops_file}"; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=regrant run=${run_id} outcome=failed reason=actuation_failed"
		UNBLOCK_REGRANT_RESULT="failed"
		return 0
	fi
	unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=regrant run=${run_id} paths=$(wc -l < "${staged_file}" | tr -d ' ') outcome=regranted"
	UNBLOCK_REGRANT_RESULT="regranted"
	return 0
}

# Issue #11082: default on; only `false` (any case) takes `cancelled` off the menu.
unblock_cancel_enabled()
{
	[ "$(printf '%s' "${UNBLOCK_JUDGE_CANCELLED_ENABLED:-true}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" != "false" ]
}

# Issue #11082: for an orchestrator child issue whose menu offers `cancelled`,
# read the tracking issue once (before the model) so the judge context lists
# its plan references (cancel_plan_refs, no plan text) and the evidence check
# can use the same body. A failed read gives no references and never fails
# the run; a plan claim made after it is treated as a failed read.
# API calls (§14): one issue read, only on this path. Audited:
# project_state_comments.json holds the tracking issue's comments, not its
# body, and context.json carries only its number.
UNBLOCK_CANCEL_TRACKING_READ="skipped"
unblock_cancel_context()
{
	local cancel_tracking="$1"
	UNBLOCK_CANCEL_TRACKING_READ="skipped"
	rm -f "${RUNTIME_DIR}/cancel_plan_refs.json"
	echo '{}' > "${RUNTIME_DIR}/tracking_issue.json"
	if [ "${ITEM_KIND}" != "issue" ] || ! [[ "${cancel_tracking}" =~ ^[1-9][0-9]*$ ]] || [ "${cancel_tracking}" = "${ITEM}" ]; then
		return 0
	fi
	jq -e '(.allowed // []) | index("cancelled") != null' "${RUNTIME_DIR}/decision.json" >/dev/null 2>&1 || return 0
	if ! gh api "repos/${REPOSITORY}/issues/${cancel_tracking}" > "${RUNTIME_DIR}/tracking_issue.json" 2>/dev/null \
		|| ! jq -e '(.number | type) == "number"' "${RUNTIME_DIR}/tracking_issue.json" >/dev/null 2>&1; then
		echo '{}' > "${RUNTIME_DIR}/tracking_issue.json"
		echo '{"refs": []}' > "${RUNTIME_DIR}/cancel_plan_refs.json"
		UNBLOCK_CANCEL_TRACKING_READ="failed"
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=cancel_tracking_read outcome=failed tracking=${cancel_tracking}"
		return 0
	fi
	UNBLOCK_CANCEL_TRACKING_READ="ok"
	unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" cancel-plan-refs --tracking-file "${RUNTIME_DIR}/tracking_issue.json" \
		--trusted-login "${UNBLOCK_LOGIN}" > "${RUNTIME_DIR}/cancel_plan_refs.json" 2>/dev/null \
		|| echo '{"refs": []}' > "${RUNTIME_DIR}/cancel_plan_refs.json"
	return 0
}

# Issue #11082: re-check a validated `cancelled` verdict's evidence from reads
# the pipeline makes itself, and find the item's open unblock fix-ups.
# Returns 0 when verified (verdict.json gains `cancel_evidence`, context.json
# `cancel_fixups`), 1 when the evidence does not hold (UNBLOCK_CANCEL_DETAIL
# names why), 2 when a read failed (UNBLOCK_CANCEL_DETAIL=read_failed).
# API calls (§14), only on this path: at most one default-branch read, two
# plan contents reads and one issue read per fix-up named by the item's
# trusted wait markers (at most 10). Audited: item_comments.json already holds
# the comment evidence and the fix-up numbers, tracking_issue.json the plan
# references; no existing read returns file contents or fix-up bodies.
UNBLOCK_CANCEL_DETAIL=""
UNBLOCK_CANCEL_KIND="none"
unblock_verify_cancel_evidence()
{
	local cancel_tracking="$1" kind default_branch="" target_json status path ref read_rc read_any="false" any_read_failed="false"
	local evidence_file="${RUNTIME_DIR}/cancel_evidence.json" plan_file="${RUNTIME_DIR}/cancel_plan.md" err_file="${RUNTIME_DIR}/cancel_read_err.txt"
	local fixup_issues="${RUNTIME_DIR}/cancel_fixup_issues.json" fixup fixups_json
	local -a refs=() fixups=() evidence_args=() target_args=()
	UNBLOCK_CANCEL_DETAIL=""
	kind="$(jq -r '.cancel_evidence_claim.kind // "none"' "${RUNTIME_DIR}/verdict.json" 2>/dev/null | tr -cd 'a-z' | cut -c1-20)"
	UNBLOCK_CANCEL_KIND="${kind:-none}"
	evidence_args=(cancel-evidence --verdict-file "${RUNTIME_DIR}/verdict.json" --item "${ITEM}"
		"--title=$(jq -r '.title // "" | tostring' "${RUNTIME_DIR}/item.json" 2>/dev/null | head -n 1 || true)"
		--comments-file "${RUNTIME_DIR}/item_comments.json" --trusted-login "${UNBLOCK_LOGIN}")
	echo '{"status": "missing", "reason": "no_claim"}' > "${evidence_file}"
	if [ "${kind}" = "plan" ]; then
		if [ "${UNBLOCK_CANCEL_TRACKING_READ}" = "failed" ]; then
			UNBLOCK_CANCEL_DETAIL="read_failed"
			return 2
		fi
		default_branch="$(git -C "${TARGET_DIR:-${SUPPORT_DIR}}" symbolic-ref --quiet --short HEAD 2>/dev/null || true)"
		if [ -z "${default_branch}" ]; then
			default_branch="$(gh api "repos/${REPOSITORY}" --jq '.default_branch // ""' 2>/dev/null || true)"
		fi
		if ! [[ "${default_branch}" =~ ^[A-Za-z0-9._/-]{1,100}$ ]]; then
			UNBLOCK_CANCEL_DETAIL="read_failed"
			return 2
		fi
		[ -s "${RUNTIME_DIR}/tracking_issue.json" ] || echo '{}' > "${RUNTIME_DIR}/tracking_issue.json"
		target_args=(cancel-target --verdict-file "${RUNTIME_DIR}/verdict.json" --tracking-file "${RUNTIME_DIR}/tracking_issue.json"
			--trusted-login "${UNBLOCK_LOGIN}" --default-branch "${default_branch}")
		if [[ "${cancel_tracking}" =~ ^[1-9][0-9]*$ ]] && [ "${cancel_tracking}" != "${ITEM}" ]; then
			target_args+=(--has-tracking)
		fi
		target_json="$(unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" "${target_args[@]}" 2>/dev/null || true)"
		status="$(jq -r '.status // ""' <<< "${target_json}" 2>/dev/null || true)"
		if [ "${status}" != "fetch" ]; then
			UNBLOCK_CANCEL_DETAIL="$(jq -r '.reason // ""' <<< "${target_json}" 2>/dev/null | tr -cd 'a-z_' | cut -c1-40 || true)"
			[ -n "${UNBLOCK_CANCEL_DETAIL}" ] || UNBLOCK_CANCEL_DETAIL="target_failed"
			return 1
		fi
		path="$(jq -r '.path // ""' <<< "${target_json}")"
		mapfile -t refs < <(jq -r '.refs[]? | strings' <<< "${target_json}" 2>/dev/null | head -n 2)
		UNBLOCK_CANCEL_DETAIL="plan_not_found"
		for ref in "${refs[@]}"; do
			read_rc=0
			# Path and ref passed the plan-reference patterns; each is URL-encoded.
			gh api -H "Accept: application/vnd.github.raw" \
				"repos/${REPOSITORY}/contents/$(jq -rn --arg p "${path}" '$p | split("/") | map(@uri) | join("/")')?ref=$(jq -rn --arg r "${ref}" '$r | @uri')" \
				> "${plan_file}.full" 2> "${err_file}" || read_rc=$?
			if [ "${read_rc}" -ne 0 ]; then
				grep -q 'HTTP 404' "${err_file}" 2>/dev/null || any_read_failed="true"
				continue
			fi
			read_any="true"
			head -c 204800 "${plan_file}.full" > "${plan_file}"
			unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" "${evidence_args[@]}" --plan-file "${plan_file}" --path "${path}" --ref "${ref}" \
				> "${evidence_file}" 2>/dev/null || echo '{"status": "missing", "reason": "evidence_check_failed"}' > "${evidence_file}"
			jq -e '.status == "verified"' "${evidence_file}" >/dev/null 2>&1 && break
		done
		rm -f "${plan_file}.full"
		if ! jq -e '.status == "verified"' "${evidence_file}" >/dev/null 2>&1; then
			if [ "${any_read_failed}" = "true" ]; then
				UNBLOCK_CANCEL_DETAIL="read_failed"
				return 2
			fi
			if [ "${read_any}" = "true" ]; then
				UNBLOCK_CANCEL_DETAIL="$(jq -r '.reason // ""' "${evidence_file}" 2>/dev/null | tr -cd 'a-z_' | cut -c1-40 || true)"
				[ -n "${UNBLOCK_CANCEL_DETAIL}" ] || UNBLOCK_CANCEL_DETAIL="no_matching_line"
			fi
			return 1
		fi
	elif [ "${kind}" = "comment" ]; then
		unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" "${evidence_args[@]}" > "${evidence_file}" 2>/dev/null \
			|| echo '{"status": "missing", "reason": "evidence_check_failed"}' > "${evidence_file}"
		if ! jq -e '.status == "verified"' "${evidence_file}" >/dev/null 2>&1; then
			UNBLOCK_CANCEL_DETAIL="$(jq -r '.reason // ""' "${evidence_file}" 2>/dev/null | tr -cd 'a-z_' | cut -c1-40 || true)"
			[ -n "${UNBLOCK_CANCEL_DETAIL}" ] || UNBLOCK_CANCEL_DETAIL="evidence_check_failed"
			return 1
		fi
	else
		UNBLOCK_CANCEL_DETAIL="no_claim"
		return 1
	fi
	# The fix-ups the item's own trusted wait markers name (open or done), the
	# same parse as unblock_latest_wait, de-duplicated, at most 10.
	mapfile -t fixups < <(jq -r --arg login "${UNBLOCK_LOGIN}" --arg item "${ITEM}" '
		[.[] | select((.user.login // "") == $login)
			| ((.body // "") | split("\n") | map(select(test("\\S"))) | last // "" | rtrimstr("\r"))
			| capture("^<!-- ai:unblock-wait:v1 item=(?<item>[0-9]+) fixup=(?<fixup>[0-9]+)(?: done)? -->$")?
			| select(.item == $item) | .fixup] | unique | .[:10][]
	' "${RUNTIME_DIR}/item_comments.json" 2>/dev/null || true)
	echo '[]' > "${fixup_issues}"
	for fixup in "${fixups[@]}"; do
		[[ "${fixup}" =~ ^[1-9][0-9]*$ ]] && [ "${fixup}" != "${ITEM}" ] || continue
		read_rc=0
		# #12591 (CONSIST-003): gh_retry retries a transient error (5xx,
		# connection reset) and stops at once on a permanent one such as
		# HTTP 404 (_is_gh_permanent_failure). It then writes the failed
		# attempt's stderr excerpt, escaped only for %, CR and LF, to its own
		# stderr, so `HTTP 404` still reaches err_file and the grep below
		# still skips a deleted or transferred fix-up. The pass-through
		# fallback keeps gh's raw stderr.
		gh_retry gh api "repos/${REPOSITORY}/issues/${fixup}" > "${RUNTIME_DIR}/cancel_fixup_issue.json" 2> "${err_file}" || read_rc=$?
		if [ "${read_rc}" -ne 0 ]; then
			# A deleted or transferred fix-up has nothing left to close.
			grep -q 'HTTP 404' "${err_file}" 2>/dev/null && continue
			UNBLOCK_CANCEL_DETAIL="read_failed"
			return 2
		fi
		if ! jq -s '.[0] + [.[1]]' "${fixup_issues}" "${RUNTIME_DIR}/cancel_fixup_issue.json" > "${fixup_issues}.tmp" 2>/dev/null; then
			rm -f "${fixup_issues}.tmp"
			UNBLOCK_CANCEL_DETAIL="read_failed"
			return 2
		fi
		mv -f "${fixup_issues}.tmp" "${fixup_issues}"
	done
	if ! fixups_json="$(unblock_py "${SUPPORT_DIR}/scripts/unblock_actions.py" cancel-fixups --issues-file "${fixup_issues}" \
		--item "${ITEM}" --trusted-login "${UNBLOCK_LOGIN}" 2>/dev/null)" \
		|| ! jq --argjson fixups "$(jq -c '.fixups // []' <<< "${fixups_json}")" '. + {cancel_fixups: $fixups}' \
			"${RUNTIME_DIR}/context.json" > "${RUNTIME_DIR}/context.json.tmp" 2>/dev/null \
		|| ! jq --slurpfile evidence "${evidence_file}" '. + {cancel_evidence: $evidence[0]}' \
			"${RUNTIME_DIR}/verdict.json" > "${RUNTIME_DIR}/verdict.json.tmp" 2>/dev/null; then
		rm -f "${RUNTIME_DIR}/context.json.tmp" "${RUNTIME_DIR}/verdict.json.tmp"
		UNBLOCK_CANCEL_DETAIL="read_failed"
		return 2
	fi
	mv -f "${RUNTIME_DIR}/context.json.tmp" "${RUNTIME_DIR}/context.json"
	mv -f "${RUNTIME_DIR}/verdict.json.tmp" "${RUNTIME_DIR}/verdict.json"
	return 0
}

# A blocked fix-up the judge filed for another item (Q56): the trusted fix-up
# marker on the first non-blank line of an issue the pipeline login authored
# (a project fix-up the poller files from a request comment starts with a
# blank line). Prints the original item number.
unblock_fixup_origin()
{
	jq -r --arg login "${UNBLOCK_LOGIN}" '
		select((.user.login // "") == $login)
		| (.body // "") | split("\n") | map(rtrimstr("\r")) | map(select(test("\\S"))) | first // ""
		| capture("^<!-- ai:unblock-fixup:v1 item=(?<item>[1-9][0-9]*) round=[1-9][0-9]* -->$")? | .item
	' "${RUNTIME_DIR}/item.json" 2>/dev/null || true
}

# Escalate a blocked fix-up once: an `ai:operator-step` entry, a marker
# comment, one WARNING. A later run finds the marker and stops quietly.
unblock_escalate_fixup()
{
	local origin="$1" ops_file="${RUNTIME_DIR}/fixup_escalate_ops.json"
	if jq -e --arg login "${UNBLOCK_LOGIN}" --arg item "${ITEM}" '
		any(.[]; (.user.login // "") == $login
			and ((.body // "") | split("\n") | map(select(test("\\S"))) | last // "" | rtrimstr("\r"))
				== "<!-- ai:unblock-fixup-escalated:v1 item=\($item) -->")
	' "${RUNTIME_DIR}/item_comments.json" >/dev/null 2>&1; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} origin=${origin} outcome=skip reason=fixup_escalated"
		return 0
	fi
	if ! unblock_py "${SUPPORT_DIR}/scripts/unblock_actions.py" fixup-escalate --context-file "${RUNTIME_DIR}/context.json" \
		--origin "${origin}" > "${ops_file}" || ! unblock_run_ops "${ops_file}"; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} origin=${origin} outcome=failed reason=fixup_escalation_failed"
		return 0
	fi
	unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} origin=${origin} outcome=escalated reason=fixup_blocked"
}

# A project may only claim an issue that its authenticated V2 state lists.
unblock_state_lists_issue()
{
	local bound_issue="$1" binding_json="$2"
	jq -e --argjson issue "${bound_issue}" 'any((.issue_number_map // {})[]; . == $issue) or any(.waves[]?.issues[]?; .github_issue == $issue) or any(.security_pass_active_fix_issues[]?; . == $issue) or any(.validation_active_fix_issues[]?; . == $issue)' "${binding_json}" >/dev/null 2>&1
}

# Facts about the PR that owns a CI-failure issue, for a standalone reissue
# (#7032). Merges `ci_owner` into context.json; unblock_actions.py decides.
# Fails open: an unreadable fact leaves today's reissue (no or `unverified`
# ci_owner). §14: no earlier call on this path reads the owning PR, its check
# runs or its head ref (the item read is an issue read).
# #10877: `unblock_resolve_ci_owner fixup` (descope / operator_step) skips the
# merged-PR required-checks gate (reissue only) and adds `lifecycle`
# (open|closed|merged) and `base_exists`: one git/ref read of the base, only
# when a closed or merged PR's base is an orchestrator/project-<n> branch and
# its head is an `ai/issue-<n>` branch (`closed_head_ref`, the head the
# poller's binding requires). A read failure other than a 404 sets
# `base_read_failed`. When the base exists, one
# issues/<n> read sets `tracking_open` (open and ai:orchestrator-tracking),
# or `tracking_read_failed` when it fails with anything but a 404 (either
# failure flag makes the caller defer the item before recording the verdict,
# as do `pr_read_failed` and `head_read_failed`, set in fix-up mode when the
# owning-PR read or an open PR's head-ref read fails with anything but a 404):
# the poller reads requests only from open tracking issues, and an abandoned
# project keeps its branch. §14: no earlier call on this path reads the
# project ref or its tracking issue. Fix-up mode takes the owning PR only
# from a check-failure-triage marker outside fenced code blocks, never a
# `Pull request:` line.
unblock_resolve_ci_owner()
{
	local owner_mode="${1:-}"
	local owner_json owner_pr owner_reason declared pr_json owner_state="verified" owner_head_sha="" owner_head_ref="" owner_base_ref="" default_branch="" ref_json
	local owner_lifecycle="" owner_base_exists="false" owner_closed_head_ref="" owner_base_read_failed="false" owner_tracking_open="false" owner_tracking_read_failed="false"
	local owner_ref_err="" owner_tracking_json=""
	UNBLOCK_CI_OWNER_STATE=""
	UNBLOCK_CI_OWNER_PR=""
	UNBLOCK_CI_OWNER_HEAD=""
	# #10877: fix-up mode ignores a marker quoted inside a fenced code block.
	local -a owner_fence_args=()
	[ "${owner_mode}" = "fixup" ] && owner_fence_args=(--outside-fences)
	owner_json="$(unblock_py "${SUPPORT_DIR}/scripts/unblock_actions.py" ci-owner --item-file "${RUNTIME_DIR}/item.json" --repo "${REPOSITORY}" ${owner_fence_args[@]+"${owner_fence_args[@]}"} 2>/dev/null)" || return 0
	owner_pr="$(jq -r '.pr // empty' <<< "${owner_json}" 2>/dev/null || true)"
	if ! [[ "${owner_pr}" =~ ^[1-9][0-9]*$ ]]; then
		owner_reason="$(jq -r '.reason // "unknown"' <<< "${owner_json}" 2>/dev/null | tr -cd 'a-z_' | cut -c1-40)"
		[ "${owner_reason}" = "not_ci_failure" ] || unblock_log "item=${ITEM} op=ci_owner outcome=none reason=${owner_reason:-unknown}"
		return 0
	fi
	if [ "${owner_mode}" = "fixup" ] && [ "$(jq -r '.reason // ""' <<< "${owner_json}" 2>/dev/null || true)" != "marker" ]; then
		unblock_log "item=${ITEM} op=ci_owner outcome=none reason=fixup_needs_marker"
		return 0
	fi
	# The marker and `Pull request:` line are issue-body text, so only an issue
	# written by the pipeline, the triage bot or a repository member names its
	# owning PR; any other author keeps today's reissue.
	if ! jq -e --arg login "${UNBLOCK_LOGIN:-}" '
		(.user.login // "") as $u
		| ($u != "") and (((.author_association // "") | IN("OWNER", "MEMBER", "COLLABORATOR"))
			or ($login != "" and $u == $login) or $u == "github-actions[bot]")
	' "${RUNTIME_DIR}/item.json" >/dev/null 2>&1; then
		unblock_log "item=${ITEM} op=ci_owner outcome=none reason=untrusted_author"
		return 0
	fi
	declared="$(jq -r '.declared_branch // ""' <<< "${owner_json}" 2>/dev/null || true)"
	# #10877: fix-up mode tells a failed pulls/<N> read (not a 404) apart from a
	# PR that was read but failed validation; the caller defers on the former.
	local owner_pr_read_rc=0 owner_pr_read_failed="false" owner_head_read_failed="false"
	pr_json="$(gh api "repos/${REPOSITORY}/pulls/${owner_pr}" 2>"${RUNTIME_DIR}/owner_pr.err")" || owner_pr_read_rc=$?
	if [ "${owner_mode}" = "fixup" ] && [ "${owner_pr_read_rc}" -ne 0 ]; then
		owner_ref_err="$(head -c 2000 "${RUNTIME_DIR}/owner_pr.err" 2>/dev/null || true)"
		[[ "${owner_ref_err}" == *"HTTP 404"* ]] || owner_pr_read_failed="true"
	fi
	rm -f -- "${RUNTIME_DIR}/owner_pr.err"
	if [ "${owner_pr_read_rc}" -ne 0 ] \
		|| ! jq -e --argjson n "${owner_pr}" --arg repo "${REPOSITORY}" '
			type == "object" and .number == $n
			and (((.head.repo.full_name // "") | ascii_downcase) == ($repo | ascii_downcase))
			and (((.base.repo.full_name // "") | ascii_downcase) == ($repo | ascii_downcase))
			and ((.head.sha // "") | test("^[0-9a-f]{40}([0-9a-f]{24})?$"))
		' <<< "${pr_json}" >/dev/null 2>&1; then
		owner_state="unverified"
		unblock_log "item=${ITEM} op=ci_owner outcome=unverified reason=pr_unverified pr=${owner_pr}"
	else
		owner_head_sha="$(jq -r '.head.sha' <<< "${pr_json}")"
		owner_head_ref="$(jq -r '.head.ref // ""' <<< "${pr_json}")"
		owner_base_ref="$(jq -r '.base.ref // ""' <<< "${pr_json}")"
		default_branch="$(jq -r '.base.repo.default_branch // ""' <<< "${pr_json}")"
		owner_lifecycle="$(jq -r 'if .merged == true then "merged" elif .state == "open" then "open" else "closed" end' <<< "${pr_json}" 2>/dev/null || true)"
		if jq -e '.merged == true' <<< "${pr_json}" >/dev/null 2>&1; then
			# Merged into the default branch or the issue's declared integration
			# branch, with the shared required-checks gate green on its head.
			if [ "${owner_mode}" != "fixup" ] && [ -n "${owner_base_ref}" ] && { [ "${owner_base_ref}" = "${default_branch}" ] || [ "${owner_base_ref}" = "${declared}" ]; } \
				&& [ -f "${SUPPORT_DIR}/scripts/gh_helpers.sh" ] && [ -f "${SUPPORT_DIR}/scripts/pr_checks_lib.sh" ] \
				&& (
					# shellcheck source=/dev/null
					source "${SUPPORT_DIR}/scripts/gh_helpers.sh" >/dev/null 2>&1 || exit 1
					# shellcheck source=/dev/null
					source "${SUPPORT_DIR}/scripts/pr_checks_lib.sh" >/dev/null 2>&1 || exit 1
					declare -F _pr_checks_completed >/dev/null 2>&1 || exit 1
					export PR_CHECKS_REPOSITORY="${REPOSITORY}"
					# Bind the named CI check to an AUTO_MERGE_WAIT_WORKFLOWS run on
					# this head, as _pr_wait_for_required_checks does: other workflows
					# also have a `lint` job, and their success is not CI's. With no
					# named check, or an unreadable runs listing, nothing proves CI
					# passed (AUTO_MERGE_WAIT_WORKFLOWS=none matches by name only).
					case "$(_pr_auto_merge_required_ci_check_name "${owner_base_ref}" 2>/dev/null)" in
						""|none|__invalid__) exit 1 ;;
					esac
					_pr_head_ci_runs_pending "${owner_head_sha}"
					case "${PR_CHECKS_RUNS_READ}" in
						true) PR_CHECKS_CI_RUN_IDS="${PR_CHECKS_RUNS_IDS}" ;;
						disabled) unset PR_CHECKS_CI_RUN_IDS ;;
						*) exit 1 ;;
					esac
					# Three arguments: the shared required-checks filter applies.
					_pr_checks_completed "${owner_pr}" "${owner_head_sha}" "${owner_base_ref}" >/dev/null 2>&1 || exit 1
					# A head with no check-runs at all is not evidence of green checks,
					# nor is an allow-all required set. The required-set filter only
					# blocks failed runs that exist, so an absent required check plus
					# an unrelated green run still returns ok: the named CI check
					# (AUTO_MERGE_REQUIRED_CI_CHECK, from the same listing) must have
					# run and succeeded. With no named check (`disabled`, the consumer
					# default) nothing proves CI passed, so the reissue stays as today.
					[ "${PR_CHECKS_LAST_TOTAL:-0}" -gt 0 ] 2>/dev/null || exit 1
					[ "${PR_CHECKS_LAST_REASON:-}" = "ok" ] || exit 1
					[ "${PR_CHECKS_LAST_CI_STATE:-unknown}" = "success" ] || exit 1
				); then
				owner_state="superseded"
			fi
		elif [ "$(jq -r '.state // ""' <<< "${pr_json}")" = "open" ] \
			&& [[ "${owner_head_ref}" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$ ]] \
			&& [[ "${owner_head_ref}" != *..* && "${owner_head_ref}" != *//* && "${owner_head_ref}" != */ && "${owner_head_ref}" != *. && "${owner_head_ref}" != *.lock ]]; then
			if ref_json="$(gh api "repos/${REPOSITORY}/git/ref/heads/${owner_head_ref}" 2>"${RUNTIME_DIR}/owner_head.err")"; then
				if jq -e --arg ref "refs/heads/${owner_head_ref}" '.ref == $ref' <<< "${ref_json}" >/dev/null 2>&1; then
					owner_state="open"
				fi
			elif [ "${owner_mode}" = "fixup" ] && [[ "${owner_head_ref}" =~ ^ai/issue-[0-9]+$ ]]; then
				# #10877: an unreadable (not 404) open head defers the fix-up. Only
				# an `ai/issue-<n>` head can take the head route
				# (fixup_triage_route), so any other head's read cannot change it.
				owner_ref_err="$(head -c 2000 "${RUNTIME_DIR}/owner_head.err" 2>/dev/null || true)"
				[[ "${owner_ref_err}" == *"HTTP 404"* ]] || owner_head_read_failed="true"
			fi
			rm -f -- "${RUNTIME_DIR}/owner_head.err"
		fi
		if [ "${owner_mode}" = "fixup" ] && [ "${owner_lifecycle}" != "open" ] && [[ "${owner_head_ref}" =~ ^ai/issue-[0-9]+$ ]]; then
			owner_closed_head_ref="${owner_head_ref}"
		fi
		[ "${owner_state}" = "open" ] || owner_head_ref=""
		# #10877: a closed or merged PR's project base must still exist, and its
		# tracking issue be open, before its fix-up is routed to that project.
		if [ "${owner_mode}" = "fixup" ] && [ -n "${owner_closed_head_ref}" ] \
			&& [[ "${owner_base_ref}" =~ ^orchestrator/project-[1-9][0-9]*$ ]]; then
			if ref_json="$(gh api "repos/${REPOSITORY}/git/ref/heads/${owner_base_ref}" 2>"${RUNTIME_DIR}/owner_ref.err")"; then
				if jq -e --arg ref "refs/heads/${owner_base_ref}" '.ref == $ref' <<< "${ref_json}" >/dev/null 2>&1; then
					owner_base_exists="true"
				fi
			else
				owner_ref_err="$(head -c 2000 "${RUNTIME_DIR}/owner_ref.err" 2>/dev/null || true)"
				# Only a confirmed 404 means the branch is gone.
				[[ "${owner_ref_err}" == *"HTTP 404"* ]] || owner_base_read_failed="true"
			fi
			rm -f -- "${RUNTIME_DIR}/owner_ref.err"
			if [ "${owner_base_exists}" = "true" ]; then
				if owner_tracking_json="$(gh api "repos/${REPOSITORY}/issues/${owner_base_ref##*-}" 2>"${RUNTIME_DIR}/owner_tracking.err")"; then
					if jq -e '.state == "open" and (.pull_request == null) and any(.labels[]?; (.name // "") == "ai:orchestrator-tracking")' <<< "${owner_tracking_json}" >/dev/null 2>&1; then
						owner_tracking_open="true"
					fi
				else
					# A failed (not 404) read is named in the route log, never
					# reported as a closed tracker.
					owner_ref_err="$(head -c 2000 "${RUNTIME_DIR}/owner_tracking.err" 2>/dev/null || true)"
					[[ "${owner_ref_err}" == *"HTTP 404"* ]] || owner_tracking_read_failed="true"
				fi
				rm -f -- "${RUNTIME_DIR}/owner_tracking.err"
			fi
		fi
		unblock_log "item=${ITEM} op=ci_owner outcome=${owner_state} pr=${owner_pr}"
	fi
	if jq --argjson n "${owner_pr}" --arg state "${owner_state}" --arg sha "${owner_head_sha}" --arg ref "${owner_head_ref}" --arg base "${owner_base_ref}" \
		--arg lifecycle "${owner_lifecycle}" --argjson base_exists "${owner_base_exists}" --arg closed_head "${owner_closed_head_ref}" \
		--argjson base_read_failed "${owner_base_read_failed}" --argjson tracking_open "${owner_tracking_open}" --argjson tracking_read_failed "${owner_tracking_read_failed}" \
		--argjson pr_read_failed "${owner_pr_read_failed}" --argjson head_read_failed "${owner_head_read_failed}" \
		'. + {ci_owner: {number: $n, state: $state, head_sha: (if $sha == "" then null else $sha end), head_ref: (if $ref == "" then null else $ref end), base_ref: (if $base == "" then null else $base end),
			lifecycle: (if $lifecycle == "" then null else $lifecycle end), base_exists: (if $base_exists then true else null end),
			closed_head_ref: (if $closed_head == "" then null else $closed_head end), base_read_failed: (if $base_read_failed then true else null end),
			tracking_open: (if $tracking_open then true else null end), tracking_read_failed: (if $tracking_read_failed then true else null end),
			pr_read_failed: (if $pr_read_failed then true else null end), head_read_failed: (if $head_read_failed then true else null end)}}' \
		"${RUNTIME_DIR}/context.json" > "${RUNTIME_DIR}/context_owner.json" 2>/dev/null \
		&& mv "${RUNTIME_DIR}/context_owner.json" "${RUNTIME_DIR}/context.json"; then
		UNBLOCK_CI_OWNER_STATE="${owner_state}"
		UNBLOCK_CI_OWNER_PR="${owner_pr}"
		UNBLOCK_CI_OWNER_HEAD="${owner_head_sha}"
	fi
	return 0
}

# Set by unblock_resolve_implementation_pr once this run parsed its answer;
# reset here so an inherited environment value is never read (#9967).
UNBLOCK_IMPL_PR_RESULT_FILE=""
# Set when that lookup ran but its read or parse failed, so the recurrence
# check keeps the hold instead of trusting a narrower listing (#9967).
UNBLOCK_IMPL_PR_LOOKUP_FAILED=""
# Set by unblock_resolve_implementation_pr to its GraphQL response file once
# the read succeeded, so unblock_resolve_own_prs reuses it (#10241, §14).
UNBLOCK_IMPL_PR_GRAPHQL_FILE=""
# Set by unblock_resolve_own_prs when it made its own successful read, so the
# cross-referenced PR list reuses it (#10881, §14).
UNBLOCK_OWN_PRS_GRAPHQL_FILE=""
# One query for both lookups (#9809, #10241): open `ai/issue-<n>` head PRs
# (with the facts the own-PR guard needs) and the issue's cross-referencing PRs.
# #11958: the issue node's `state` and labels serve the source-issue close
# (unblock_resolve_source_issue); the other parsers ignore them.
# shellcheck disable=SC2016
UNBLOCK_OWN_PR_GRAPHQL_QUERY='query($owner:String!,$name:String!,$head:String!,$number:Int!){repository(owner:$owner,name:$name){defaultBranchRef{name} pullRequests(headRefName:$head,states:OPEN,first:20){pageInfo{hasNextPage} nodes{number state headRefName headRefOid mergeStateStatus headRepository{nameWithOwner} author{login} labels(first:50){nodes{name}} commits(last:1){nodes{commit{oid status{headGate:context(name:"ai-review/head-gate"){state creator{login}} ciFinal:context(name:"ci/final"){state creator{login}}}}}}}} issue(number:$number){state labels(first:50){nodes{name}} timelineItems(itemTypes:[CROSS_REFERENCED_EVENT],last:50){nodes{... on CrossReferencedEvent{source{... on PullRequest{number state body merged mergedAt baseRefName mergeCommit{oid} repository{nameWithOwner} headRepository{nameWithOwner} author{login} authorAssociation}}}}}}}}'

# Existing-PR routing (#9809). Default on: unset, empty or `true`; `false`
# turns it off; any other value turns it off and says so.
unblock_existing_pr_routing_enabled()
{
	case "$(printf '%s' "${UNBLOCK_EXISTING_PR_ROUTING_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
		""|true) return 0 ;;
		false) return 1 ;;
	esac
	echo "::warning::UNBLOCK_EXISTING_PR_ROUTING_ENABLED is not true or false; existing-PR routing is off" >&2
	unblock_log "item=${ITEM:-} op=impl_pr outcome=disabled reason=invalid_flag"
	return 1
}

# The issue's own open implementation PR (#9809): merges `implementation_pr`
# into context.json so unblock_actions.py reset_ops sends the reset there
# instead of posting `/approved`. Fails open: an unreadable or ambiguous read
# leaves context.json unchanged and today's reset runs.
# §14 audit: for an issue item the earlier reads on this path are the issue,
# its comments and run metadata; none returns pull requests (the only PR read,
# `pulls/${ITEM}`, is for a PR item). One GraphQL call returns both lookups:
# open `ai/issue-<n>` head PRs and the issue's cross-referencing PRs.
unblock_resolve_implementation_pr()
{
	local owner name graphql_file result_file impl_pr impl_reason
	[ "${ITEM_KIND:-}" = "issue" ] || return 0
	case "${ITEM_STOP:-}" in
		# #10796: watchdog-stall matches EXISTING_PR_ROUTED_STOPS in unblock_actions.py.
		needs-human|blocked|scope-blocked|destructive-blocked|implement-diagnose-failed|watchdog-stall) ;;
		*) return 0 ;;
	esac
	unblock_existing_pr_routing_enabled || return 0
	owner="${REPOSITORY%%/*}"
	name="${REPOSITORY#*/}"
	graphql_file="${RUNTIME_DIR}/impl_pr_graphql.json"
	result_file="${RUNTIME_DIR}/impl_pr.json"
	# Plain `gh` like unblock_resolve_ci_owner: the CONSIST-001 gh_retry list is
	# fixed, and a failed read only keeps today's reset.
	if ! gh api graphql \
		-f query="${UNBLOCK_OWN_PR_GRAPHQL_QUERY}" \
		-f owner="${owner}" -f name="${name}" -f head="ai/issue-${ITEM}" -F number="${ITEM}" \
		> "${graphql_file}" 2>/dev/null; then
		unblock_log "item=${ITEM} op=impl_pr outcome=unavailable reason=read_failed"
		UNBLOCK_IMPL_PR_LOOKUP_FAILED="true"
		return 0
	fi
	# #10241: unblock_resolve_own_prs reads the same response; no second call.
	UNBLOCK_IMPL_PR_GRAPHQL_FILE="${graphql_file}"
	if ! unblock_py "${SUPPORT_DIR}/scripts/unblock_actions.py" impl-pr --graphql-file "${graphql_file}" --item "${ITEM}" \
		--repo "${REPOSITORY}" --pipeline-login "${UNBLOCK_LOGIN:-}" > "${result_file}" 2>/dev/null; then
		unblock_log "item=${ITEM} op=impl_pr outcome=unavailable reason=parse_failed"
		UNBLOCK_IMPL_PR_LOOKUP_FAILED="true"
		return 0
	fi
	# #9967: the placeholder_retired recurrence check reuses this run's answer.
	UNBLOCK_IMPL_PR_RESULT_FILE="${result_file}"
	impl_pr="$(jq -r '.pr // empty' "${result_file}" 2>/dev/null || true)"
	impl_reason="$(jq -r '.reason // "unknown"' "${result_file}" 2>/dev/null | tr -cd 'a-z_' | cut -c1-40 || true)"
	if ! [[ "${impl_pr}" =~ ^[1-9][0-9]{0,8}$ ]]; then
		if [ "${impl_reason}" = "unreadable" ]; then
			unblock_log "item=${ITEM} op=impl_pr outcome=unavailable reason=unreadable"
		else
			unblock_log "item=${ITEM} op=impl_pr outcome=none reason=${impl_reason:-unknown}"
		fi
		return 0
	fi
	if jq --argjson n "${impl_pr}" '. + {implementation_pr: $n}' "${RUNTIME_DIR}/context.json" > "${RUNTIME_DIR}/context_impl_pr.json" 2>/dev/null \
		&& mv "${RUNTIME_DIR}/context_impl_pr.json" "${RUNTIME_DIR}/context.json"; then
		unblock_log "item=${ITEM} op=impl_pr outcome=found pr=${impl_pr} reason=${impl_reason}"
	else
		rm -f "${RUNTIME_DIR}/context_impl_pr.json"
		unblock_log "item=${ITEM} op=impl_pr outcome=unavailable reason=context_write_failed pr=${impl_pr}"
	fi
	return 0
}

# Own-PR reissue guard (#10241). Default on: only `false` (any case) turns it
# off; a typo keeps the guard, which fails toward no duplicate.
unblock_reissue_own_pr_guard_enabled()
{
	[ "$(printf '%s' "${UNBLOCK_REISSUE_OWN_PR_GUARD_ENABLED:-true}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" != "false" ]
}

# The issue's own open pull requests (#10241, G1): merges `own_prs` into
# context.json for unblock_actions.py and the judge context. Only the API's
# head ref, head repository, author and status creator decide; model text and
# the issue body never do. A failed read, parse or context write is recorded
# as `unknown` (never as "none"), which refuses a reissue.
# §14 audit: the #9809 lookup's GraphQL response is reused when this run made
# it (one call for both); otherwise this is the one GraphQL read for the item.
unblock_resolve_own_prs()
{
	local owner name graphql_file result_file reason="read" count own_wait_label="${MERGE_LEASE_WAIT_LABEL:-}"
	[ "${ITEM_KIND:-}" = "issue" ] || return 0
	unblock_reissue_own_pr_guard_enabled || return 0
	result_file="${RUNTIME_DIR}/own_prs.json"
	printf '{"status":"unknown","prs":[]}\n' > "${result_file}"
	if [ -n "${UNBLOCK_IMPL_PR_GRAPHQL_FILE:-}" ] && [ -s "${UNBLOCK_IMPL_PR_GRAPHQL_FILE}" ]; then
		graphql_file="${UNBLOCK_IMPL_PR_GRAPHQL_FILE}"
		reason="reused"
	else
		owner="${REPOSITORY%%/*}"
		name="${REPOSITORY#*/}"
		graphql_file="${RUNTIME_DIR}/own_prs_graphql.json"
		if ! gh api graphql \
			-f query="${UNBLOCK_OWN_PR_GRAPHQL_QUERY}" \
			-f owner="${owner}" -f name="${name}" -f head="ai/issue-${ITEM}" -F number="${ITEM}" \
			> "${graphql_file}" 2>/dev/null; then
			graphql_file=""
			reason="read_failed"
		else
			UNBLOCK_OWN_PRS_GRAPHQL_FILE="${graphql_file}"
		fi
	fi
	# The parser marks `lease_wait` by the repository's merge-lease wait label.
	# unblock_judge.yml does not forward MERGE_LEASE_WAIT_LABEL, so when it is
	# unset the repository variable is read once. §14 audit: no other call in
	# this run returns repository variables (the placeholder hold reads only its
	# own name). The read is skipped when the response has no open
	# `ai/issue-<n>` node the parser would keep (same repository and, when the
	# pipeline login is known, its author): the label cannot change the result,
	# and a fork or other-author PR must not turn a failed read into `unknown`.
	# A missing variable (HTTP 404) keeps the default label; any other failed
	# read makes the facts `unknown` (reason=label_read_failed), so a
	# custom-labelled lease-waiting PR is never closed by a re-issue.
	if [ -n "${graphql_file}" ] && [ -z "${own_wait_label}" ] \
		&& ! jq -e --arg h "ai/issue-${ITEM}" --arg r "${REPOSITORY}" --arg l "${UNBLOCK_LOGIN:-}" '[.data.repository.pullRequests.nodes[]? | select(type == "object" and .headRefName == $h and .state == "OPEN"
			and (((.headRepository.nameWithOwner? // "") | tostring | ascii_downcase) == ($r | ascii_downcase))
			and ($l == "" or ((.author.login? // "") == $l)))] | length == 0' "${graphql_file}" >/dev/null 2>&1; then
		local own_label_rc=0 own_label_err="${RUNTIME_DIR}/own_wait_label.err"
		own_wait_label="$(gh api "repos/${REPOSITORY}/actions/variables/MERGE_LEASE_WAIT_LABEL" --jq '.value // ""' 2>"${own_label_err}")" || own_label_rc=$?
		own_wait_label="$(printf '%s\n' "${own_wait_label}" | head -n 1 | tr -d '[:cntrl:]' | cut -c1-100)"
		if [ "${own_label_rc}" != "0" ]; then
			own_wait_label=""
			if ! grep -q 'HTTP 404' "${own_label_err}" 2>/dev/null; then
				graphql_file=""
				reason="label_read_failed"
			fi
		fi
		rm -f "${own_label_err}"
	fi
	# #11861: the own-PR hold hand-back reads the same wait label (run-scoped).
	UNBLOCK_OWN_PR_WAIT_LABEL="${own_wait_label}"
	if [ -n "${graphql_file}" ] && ! MERGE_LEASE_WAIT_LABEL="${own_wait_label:-ai:merge-lease-wait}" unblock_py "${SUPPORT_DIR}/scripts/unblock_actions.py" own-prs --graphql-file "${graphql_file}" \
		--item "${ITEM}" --repo "${REPOSITORY}" --pipeline-login "${UNBLOCK_LOGIN:-}" > "${result_file}" 2>/dev/null; then
		printf '{"status":"unknown","prs":[]}\n' > "${result_file}"
		reason="parse_failed"
	fi
	if ! jq -e '.status == "ok" and (.prs | type) == "array"' "${result_file}" >/dev/null 2>&1; then
		printf '{"status":"unknown","prs":[]}\n' > "${result_file}"
		if [ "${reason}" = "read" ] || [ "${reason}" = "reused" ]; then
			reason="unreadable"
		fi
	fi
	if ! jq --slurpfile own "${result_file}" '. + {own_prs: $own[0]}' "${RUNTIME_DIR}/context.json" > "${RUNTIME_DIR}/context_own_prs.json" 2>/dev/null \
		|| ! mv "${RUNTIME_DIR}/context_own_prs.json" "${RUNTIME_DIR}/context.json"; then
		rm -f "${RUNTIME_DIR}/context_own_prs.json"
		# The reissue guard runs with --require-facts, so a missing key is `unknown` there too.
		unblock_log "item=${ITEM} op=own_prs outcome=unknown count=0 reason=context_write_failed"
		return 0
	fi
	if jq -e '.status == "ok"' "${result_file}" >/dev/null 2>&1; then
		count="$(jq -r '.prs | length' "${result_file}" 2>/dev/null | tr -cd '0-9' | cut -c1-3)"
		unblock_log "item=${ITEM} op=own_prs outcome=ok count=${count:-0} reason=${reason}"
	else
		unblock_log "item=${ITEM} op=own_prs outcome=unknown count=0 reason=${reason}"
	fi
	return 0
}

# A re-issued or closed trusted PR's own issue (#11958): merges `source_issue`
# into context.json so unblock_actions.py plan comments on that issue and
# closes it as not planned. GitHub starts no `pull_request: closed` run for a
# PR with a merge conflict, so Issue-PR Status Sync never closes the issue and
# stall recovery would build it again next to the replacement.
# Binding follows issue_pr_status.yml (#7160), never the PR body: the head
# repository is this repository (part of trust), the head is
# `ai/issue-<n>`, n is not the item, and the PR author is the pipeline login.
# Args: verdict name, PR head ref, PR author, trusted flag. Fails open: an
# unbound head, a failed read, parse or context write leaves context.json
# unchanged (logged), so the re-issue or close goes ahead without the issue close.
# §14 audit: the earlier reads on this path are the PR (`pulls/<item>`), its
# diff and the `chain_title` issue read, which returns only the title (no
# state check against open PRs); the "other open PR on the same head" fact
# needs a pull-request read anyway, so one GraphQL call with the existing
# UNBLOCK_OWN_PR_GRAPHQL_QUERY replaces two REST reads. It runs only for a
# trusted, bound PR with a `reissue` or unparked `close` verdict.
unblock_resolve_source_issue()
{
	local verdict_name="$1" head_ref="$2" pr_author="$3" trusted="$4" source_number="" owner name graphql_file result_file
	[ "${ITEM_KIND:-}" = "pr" ] && [ "${trusted}" = "true" ] || return 0
	case "${verdict_name}" in
		reissue) ;;
		close)
			# A close the needs-human digest parks never closes the PR.
			if jq -e '(.terminal_reason // "" | tostring) != ""' "${RUNTIME_DIR}/verdict.json" >/dev/null 2>&1 \
				&& jq -e '.needs_human_digest == true' "${RUNTIME_DIR}/context.json" >/dev/null 2>&1; then
				return 0
			fi
			;;
		*) return 0 ;;
	esac
	if [[ ! "${head_ref}" =~ ^ai/issue-([1-9][0-9]{0,9})$ ]]; then
		unblock_log "item=${ITEM} op=source_issue_close issue=none outcome=skip reason=unbound_head"
		return 0
	fi
	source_number="${BASH_REMATCH[1]}"
	if [ "${source_number}" = "${ITEM}" ]; then
		unblock_log "item=${ITEM} op=source_issue_close issue=${source_number} outcome=skip reason=self_reference"
		return 0
	fi
	if [ -z "${UNBLOCK_LOGIN:-}" ]; then
		unblock_log "item=${ITEM} op=source_issue_close issue=${source_number} outcome=skip reason=login_unknown"
		return 0
	fi
	if [ "${pr_author}" != "${UNBLOCK_LOGIN}" ]; then
		unblock_log "item=${ITEM} op=source_issue_close issue=${source_number} outcome=skip reason=author_mismatch"
		return 0
	fi
	owner="${REPOSITORY%%/*}"
	name="${REPOSITORY#*/}"
	graphql_file="${RUNTIME_DIR}/source_issue_graphql.json"
	result_file="${RUNTIME_DIR}/source_issue.json"
	# Plain `gh` like unblock_resolve_implementation_pr: a failed read only skips the close.
	if ! gh api graphql \
		-f query="${UNBLOCK_OWN_PR_GRAPHQL_QUERY}" \
		-f owner="${owner}" -f name="${name}" -f head="ai/issue-${source_number}" -F number="${source_number}" \
		> "${graphql_file}" 2>/dev/null; then
		unblock_log "item=${ITEM} op=source_issue_close issue=${source_number} outcome=skip reason=read_failed"
		return 0
	fi
	if ! unblock_py "${SUPPORT_DIR}/scripts/unblock_actions.py" source-issue --graphql-file "${graphql_file}" --pr "${ITEM}" \
		--issue "${source_number}" --repo "${REPOSITORY}" > "${result_file}" 2>/dev/null \
		|| ! jq -e '.status | type == "string"' "${result_file}" >/dev/null 2>&1; then
		unblock_log "item=${ITEM} op=source_issue_close issue=${source_number} outcome=skip reason=parse_failed"
		return 0
	fi
	if ! jq --slurpfile facts "${result_file}" '. + {source_issue: $facts[0]}' "${RUNTIME_DIR}/context.json" > "${RUNTIME_DIR}/context_source_issue.json" 2>/dev/null \
		|| ! mv "${RUNTIME_DIR}/context_source_issue.json" "${RUNTIME_DIR}/context.json"; then
		rm -f "${RUNTIME_DIR}/context_source_issue.json"
		unblock_log "item=${ITEM} op=source_issue_close issue=${source_number} outcome=skip reason=context_write_failed"
		return 0
	fi
	return 0
}

# The issue's cross-referenced pull requests with their merge facts (#10881):
# writes RUNTIME_DIR/cross_ref_prs.json for the judge context and the
# `delivers` trust check. Only for an issue item with
# UNBLOCK_HOLD_DELIVERED_CLOSE_ENABLED on. §14 audit: no read of its own; it
# parses the GraphQL response unblock_resolve_implementation_pr or
# unblock_resolve_own_prs already fetched, and fails open without one.
unblock_resolve_cross_ref_prs()
{
	local graphql_file="" result_file="${RUNTIME_DIR}/cross_ref_prs.json" count reason
	rm -f "${result_file}"
	[ "${ITEM_KIND:-}" = "issue" ] || return 0
	# Same scope as unblock_hold_delivered_close: standalone issues only (no
	# tracking issue; `tracking` is unblock_main's local), never ai:check-triage
	# or ai:orchestrator-managed (even without a parseable tracking line).
	[ -z "${tracking:-}" ] || return 0
	jq -e 'type == "array" and index("ai:check-triage") == null and index("ai:orchestrator-managed") == null' \
		"${RUNTIME_DIR}/labels.json" >/dev/null 2>&1 || return 0
	unblock_hold_delivered_close_enabled || return 0
	if [ -n "${UNBLOCK_IMPL_PR_GRAPHQL_FILE:-}" ] && [ -s "${UNBLOCK_IMPL_PR_GRAPHQL_FILE}" ]; then
		graphql_file="${UNBLOCK_IMPL_PR_GRAPHQL_FILE}"
	elif [ -n "${UNBLOCK_OWN_PRS_GRAPHQL_FILE:-}" ] && [ -s "${UNBLOCK_OWN_PRS_GRAPHQL_FILE}" ]; then
		graphql_file="${UNBLOCK_OWN_PRS_GRAPHQL_FILE}"
	fi
	if [ -z "${graphql_file}" ]; then
		unblock_log "item=${ITEM} op=cross_ref_prs outcome=unavailable count=0 reason=no_shared_read"
		return 0
	fi
	if ! unblock_py "${SUPPORT_DIR}/scripts/unblock_actions.py" cross-ref-prs --graphql-file "${graphql_file}" --item "${ITEM}" \
		--repo "${REPOSITORY}" --pipeline-login "${UNBLOCK_LOGIN:-}" > "${result_file}" 2>/dev/null \
		|| ! jq -e '.status == "ok" and (.prs | type) == "array"' "${result_file}" >/dev/null 2>&1; then
		reason="$(jq -r '.status // "parse_failed"' "${result_file}" 2>/dev/null | tr -cd 'a-z_' | cut -c1-40)"
		rm -f "${result_file}"
		unblock_log "item=${ITEM} op=cross_ref_prs outcome=unavailable count=0 reason=${reason:-parse_failed}"
		return 0
	fi
	count="$(jq -r '.prs | length' "${result_file}" 2>/dev/null | tr -cd '0-9' | cut -c1-3)"
	unblock_log "item=${ITEM} op=cross_ref_prs outcome=ok count=${count:-0} reason=read"
	return 0
}

# G2 (#10241): asks unblock_actions.py whether a standalone issue's `reissue`
# must be refused because its own PR is green, lease-waiting or unreadable.
# Returns 0 when it refused (the comment is posted or its failure logged; the
# caller stops: no round marker, no ops), 1 when the reissue may proceed.
unblock_reissue_own_pr_guard()
{
	local fp="$1" guard_file outcome="" reason pr body
	unblock_reissue_own_pr_guard_enabled || return 1
	guard_file="${RUNTIME_DIR}/own_pr_guard.json"
	if unblock_py "${SUPPORT_DIR}/scripts/unblock_actions.py" own-pr-guard --context-file "${RUNTIME_DIR}/context.json" \
		--require-facts > "${guard_file}" 2>/dev/null; then
		outcome="$(jq -r '.outcome // ""' "${guard_file}" 2>/dev/null || true)"
	fi
	case "${outcome}" in
		proceed|disabled) return 1 ;;
		refused)
			reason="$(jq -r '.reason // ""' "${guard_file}" | tr -cd 'a-z_' | cut -c1-40)"
			pr="$(jq -r '.pr // "unknown"' "${guard_file}" | tr -cd 'a-z0-9' | cut -c1-20)"
			body="$(jq -r '.body // ""' "${guard_file}")"
			;;
		*)
			# Fail closed: a guard that cannot answer never lets a duplicate through.
			reason="own_pr_unknown"
			pr="unknown"
			body=""
			;;
	esac
	case "${reason}" in
		own_pr_green|own_pr_lease_wait|own_pr_unknown) ;;
		*) reason="own_pr_unknown"; pr="unknown"; body="" ;;
	esac
	if [ -z "${body}" ]; then
		body="The unblock judge chose \`reissue\` for #${ITEM}, but nothing was re-issued: its open pull requests could not be checked, so a replacement could duplicate one of them. This item keeps its block and the unblock judge decides again on a later run.

<!-- ai:unblock-wait:v1 item=${ITEM} reason=${reason} pr=${pr:-unknown} -->"
	fi
	if ! gh api "repos/${REPOSITORY}/issues/${ITEM}/comments" -f body="${body}" >/dev/null 2>&1; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} verdict=reissue outcome=skip reason=record_failed"
		return 0
	fi
	unblock_log "item=${ITEM} op=reissue outcome=refused reason=${reason} pr=${pr:-unknown}"
	return 0
}

# Protected-path handoff (#7060), off by default: only a scope-blocked issue
# (the stop the automation-path guard latches) is ever held.
# #10383: UNBLOCK_FIXUP_HEAD_ROUTING_ENABLED; unset, empty or `true` (any
# case) is on, `false` off, any other value off with a warning.
unblock_fixup_head_routing_enabled()
{
	case "$(printf '%s' "${UNBLOCK_FIXUP_HEAD_ROUTING_ENABLED:-true}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" in
		""|true) return 0 ;;
		false) return 1 ;;
	esac
	echo "::warning::UNBLOCK_FIXUP_HEAD_ROUTING_ENABLED is not true or false; fix-up head routing is off" >&2
	return 1
}

# #10383: a standalone trusted PR's `descope` / `operator_step` verdict. Asks
# unblock_actions.py fixup-route where its fix-up may go; for a head every
# name rule allows, reads the branch protection once and asks again. A refused
# head with the digest on comes back as a `close` verdict
# (terminal_reason fixup_head_unroutable), written over verdict.json, so the
# normal path records a close and parks the PR. Returns 1 when nothing may be
# recorded this run (the next run retries).
unblock_fixup_head_route()
{
	local route_file="${RUNTIME_DIR}/fixup_route.json" route reason head head_log head_uri protected_raw outcome route_action
	head="$(jq -r '.pr_head_ref // "" | strings' "${RUNTIME_DIR}/context.json" 2>/dev/null | head -n 1 || true)"
	head_log="$(printf '%s' "${head}" | tr -cd 'A-Za-z0-9._/-' | cut -c1-200)"
	if ! unblock_py "${SUPPORT_DIR}/scripts/unblock_actions.py" fixup-route --verdict-file "${RUNTIME_DIR}/verdict.json" \
		--context-file "${RUNTIME_DIR}/context.json" > "${route_file}"; then
		unblock_log "item=${ITEM} op=fixup_route outcome=skip reason=route_failed head=${head_log}"
		return 1
	fi
	route="$(jq -r '.route // ""' "${route_file}" 2>/dev/null || true)"
	if [ "${route}" = "check_protection" ]; then
		# §14: the pulls read (pr_json), the issue read and the GraphQL reads this
		# run already made carry no branch protection, so this is one extra GET,
		# only for a standalone trusted PR given a descope / operator_step verdict
		# whose head passed every name rule (unblock_actions.py validated it).
		# The branch is one path segment, so a `claude/...` head is URL-encoded
		# (as scripts/pr_checks_lib.sh does); an empty encoding fails closed.
		head_uri="$(printf '%s' "${head}" | jq -sRr '@uri' 2>/dev/null || true)"
		protected_raw=""
		[ -n "${head_uri}" ] && protected_raw="$(gh_retry gh api "repos/${REPOSITORY}/branches/${head_uri}" --jq '.protected' 2>/dev/null | head -n 1 || true)"
		case "${protected_raw}" in
			true|false) ;;
			*)
				unblock_log "item=${ITEM} op=fixup_route outcome=skip reason=protection_unavailable head=${head_log}"
				return 1
				;;
		esac
		if ! jq --argjson protected "${protected_raw}" '. + {pr_head_protected: $protected}' "${RUNTIME_DIR}/context.json" > "${RUNTIME_DIR}/context_route.json" \
			|| ! cp "${RUNTIME_DIR}/context_route.json" "${RUNTIME_DIR}/context.json" \
			|| ! unblock_py "${SUPPORT_DIR}/scripts/unblock_actions.py" fixup-route --verdict-file "${RUNTIME_DIR}/verdict.json" \
				--context-file "${RUNTIME_DIR}/context.json" > "${route_file}"; then
			unblock_log "item=${ITEM} op=fixup_route outcome=skip reason=route_failed head=${head_log}"
			return 1
		fi
		route="$(jq -r '.route // ""' "${route_file}" 2>/dev/null || true)"
	fi
	reason="$(jq -r '.reason // ""' "${route_file}" 2>/dev/null | tr -cd 'a-z_' | cut -c1-40)"
	if jq -e '.verdict.verdict == "close" and .verdict.terminal_reason == "fixup_head_unroutable"' "${route_file}" >/dev/null 2>&1; then
		if ! jq '.verdict' "${route_file}" > "${RUNTIME_DIR}/verdict_route.json" \
			|| ! cp "${RUNTIME_DIR}/verdict_route.json" "${RUNTIME_DIR}/verdict.json"; then
			unblock_log "item=${ITEM} op=fixup_route outcome=skip reason=route_failed head=${head_log}"
			return 1
		fi
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=fixup_route outcome=refused reason=${reason} action=park head=${head_log}"
		return 0
	fi
	case "${route}" in
		head) outcome="head" ;;
		refuse) outcome="refused" ;;
		legacy|check_protection) outcome="legacy" ;;
		*) outcome="none" ;;
	esac
	if [ "${outcome}" = "refused" ]; then
		# Only with the digest off: the verdict is kept and the fix-up filed
		# without the line (`action=fixup`). A parking rewrite returned above.
		route_action="$(jq -r '.action // "fixup"' "${route_file}" 2>/dev/null | tr -cd 'a-z' | cut -c1-10)"
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=fixup_route outcome=refused reason=${reason} action=${route_action:-fixup} head=${head_log}"
	else
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=fixup_route outcome=${outcome} reason=${reason} head=${head_log}"
	fi
	return 0
}

unblock_protected_handoff_applies()
{
	[ "$(printf '%s' "${UNBLOCK_PROTECTED_HANDOFF_ENABLED:-false}" | tr '[:upper:]' '[:lower:]')" = "true" ] \
		&& [ "${ITEM_KIND}" = "issue" ] && [ "${ITEM_STOP}" = "scope-blocked" ]
}

# Parses the newest trusted automation-path rejection from the comments this
# run already fetched into ${RUNTIME_DIR}/protected_rejection.json, once per
# run. An unreadable result is written as status none and logged.
UNBLOCK_PROTECTED_REJECTION_LOADED=""
unblock_protected_rejection_load()
{
	local protected_file="${RUNTIME_DIR}/protected_rejection.json"
	if [ "${UNBLOCK_PROTECTED_REJECTION_LOADED}" = "true" ] && [ -f "${protected_file}" ]; then
		return 0
	fi
	if ! unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" protected-rejection --item "${ITEM}" \
		--comments-file "${RUNTIME_DIR}/item_comments.json" --trusted-login "${UNBLOCK_LOGIN}" > "${protected_file}" \
		|| ! jq -e 'type == "object"' "${protected_file}" >/dev/null 2>&1; then
		echo '{"status":"none","reason":"unreadable"}' > "${protected_file}"
		unblock_log "item=${ITEM} op=protected_rejection outcome=failed reason=unreadable"
	fi
	UNBLOCK_PROTECTED_REJECTION_LOADED="true"
}

# Adds the loaded rejection to context.json for unblock_actions.py.
unblock_protected_context_merge()
{
	if jq --slurpfile protected "${RUNTIME_DIR}/protected_rejection.json" \
		'. + {protected_rejection: ($protected[0] | {guard, run, paths, truncated})}' \
		"${RUNTIME_DIR}/context.json" > "${RUNTIME_DIR}/context.json.tmp" 2>/dev/null; then
		mv "${RUNTIME_DIR}/context.json.tmp" "${RUNTIME_DIR}/context.json"
		return 0
	fi
	rm -f "${RUNTIME_DIR}/context.json.tmp"
	unblock_log "item=${ITEM} op=protected_rejection outcome=failed reason=context_merge"
	return 1
}

# #10796: whether the pipeline watchdog routed this label-less item here.
# Prints ok | none | untrusted | stale | wrong_head | error for the newest
# routing marker (`ai:pipeline-watchdog-route:v1`, the comment's last
# non-empty line) naming the item. Only the pipeline login's marker counts;
# it must be younger than PIPELINE_WATCHDOG_ROUTE_MARKER_MAX_HOURS (default
# 24) and, for a PR, name the current head. Comment text decides nothing else.
unblock_watchdog_marker_status()
{
	local comments_file="$1" item="$2" login="$3" head="${4:-}" max_hours="${PIPELINE_WATCHDOG_ROUTE_MARKER_MAX_HOURS:-24}"
	[[ "${max_hours}" =~ ^[0-9]{1,4}$ ]] || max_hours=24
	jq -r --arg login "${login}" --arg item "${item}" --arg head "${head}" --argjson maxh "${max_hours}" '
		def marker: ((.body // "") | split("\n") | map(rtrimstr("\r") | gsub("^\\s+|\\s+$"; "")) | map(select(length > 0)) | (last // ""))
			| capture("^<!-- ai:pipeline-watchdog-route:v1 item=(?<item>[1-9][0-9]*) kind=(?<kind>[1-7]) reason=(?<reason>[a-z0-9_]{1,60}) fp=(?<fp>[0-9a-f]{12})(?: head=(?<head>[0-9a-f]{40}))? -->$");
		[.[]? | select(type == "object") | {login: (.user.login // ""), created: (.created_at // ""), m: marker} | select(.m.item == $item)] as $all
		| ($all | map(select(.login == $login)) | sort_by(.created) | last) as $t
		| if $t == null then (if ($all | length) > 0 then "untrusted" else "none" end)
			elif ((try ($t.created | fromdateiso8601) catch 0) as $c | (now - $c) > ($maxh * 3600)) then "stale"
			elif ($head != "" and ($t.m.head // "") != $head) then "wrong_head"
			else "ok" end' "${comments_file}" 2>/dev/null || echo "error"
}

# #10796: the newest trusted routing marker naming the item, as
# "<kind> <fp> <head>" (head empty for an issue), or nothing. The judge records
# it when it substitutes `watchdog-stall` and requires the same marker before
# acting, so a verdict made for one stall (or head) never acts on another.
unblock_watchdog_marker_ref()
{
	local comments_file="$1" item="$2" login="$3"
	jq -r --arg login "${login}" --arg item "${item}" '
		[.[]? | select(type == "object" and (.user.login // "") == $login)
			| {created: (.created_at // ""), m: ((.body // "") | split("\n") | map(rtrimstr("\r") | gsub("^\\s+|\\s+$"; "")) | map(select(length > 0)) | (last // "")
				| capture("^<!-- ai:pipeline-watchdog-route:v1 item=(?<item>[1-9][0-9]*) kind=(?<kind>[1-7]) reason=[a-z0-9_]{1,60} fp=(?<fp>[0-9a-f]{12})(?: head=(?<head>[0-9a-f]{40}))? -->$")?)}
			| select(.m.item == $item)] | sort_by(.created) | last
		| if . == null then "" else "\(.m.kind) \(.m.fp) \(.m.head // "")" end' "${comments_file}" 2>/dev/null || true
}

# #10796: before any side effect of a verdict on a `watchdog-stall` item (the
# `wait` hold, the reissue guard, the round marker, the actions) the routed
# stall must still hold on fresh reads: the item is open and still has no block
# label, its newest trusted routing marker is fresh, names the current head for
# a PR and is the very marker the verdict was based on (`watchdog_marker_ref`
# of unblock_main), and a kind-2 marker's phase label (the one its fingerprint
# names) is still present. Logs and returns 1 otherwise; any read failure fails
# closed. Reads unblock_main's locals (fp, verdict_name, watchdog_marker_ref).
unblock_watchdog_stall_recheck()
{
	local recheck_stop_json recheck_stop recheck_head="" recheck_marker_state="" recheck_ref recheck_marker_kind recheck_marker_fp recheck_phase_ok="false" recheck_label
	local log_prefix="item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp:-} verdict=${verdict_name:-}"
	if ! gh_retry gh api "repos/${REPOSITORY}/issues/${ITEM}" > "${RUNTIME_DIR}/item_watchdog_recheck.json" 2>/dev/null \
		|| ! jq -e '.number' "${RUNTIME_DIR}/item_watchdog_recheck.json" >/dev/null 2>&1; then
		unblock_log "${log_prefix} outcome=skip reason=block_state_recheck_unavailable"
		return 1
	fi
	if [ "$(jq -r '.state' "${RUNTIME_DIR}/item_watchdog_recheck.json")" != "open" ]; then
		unblock_log "${log_prefix} outcome=skip reason=block_state_changed detail=closed"
		return 1
	fi
	# A watchdog-stall item stays one only while it has no block label.
	local -a recheck_watchdog_args=(--watchdog-stall)
	if ! recheck_stop_json="$(unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" stop \
		--labels-json "$(jq -c '[.labels[]?.name]' "${RUNTIME_DIR}/item_watchdog_recheck.json")" "${recheck_watchdog_args[@]}" 2>/dev/null)"; then
		unblock_log "${log_prefix} outcome=skip reason=block_state_recheck_unavailable"
		return 1
	fi
	recheck_stop="$(jq -r '.stop // ""' <<< "${recheck_stop_json}" 2>/dev/null || true)"
	if [ "${recheck_stop}" != "${ITEM_STOP}" ]; then
		unblock_log "${log_prefix} outcome=skip reason=block_state_changed detail=stop_changed"
		return 1
	fi
	# Label absence alone does not prove the routed stall still holds.
	if [ "${ITEM_KIND}" = "pr" ]; then
		recheck_head="$(gh_retry gh api "repos/${REPOSITORY}/pulls/${ITEM}" --jq '.head.sha // ""' 2>/dev/null || true)"
	fi
	if { [ "${ITEM_KIND}" = "pr" ] && ! [[ "${recheck_head}" =~ ^[0-9a-f]{40}$ ]]; } \
		|| ! unblock_fetch_comments "${ITEM}" "${RUNTIME_DIR}/item_comments_watchdog_recheck.json"; then
		unblock_log "${log_prefix} outcome=skip reason=block_state_recheck_unavailable"
		return 1
	fi
	recheck_marker_state="$(unblock_watchdog_marker_status "${RUNTIME_DIR}/item_comments_watchdog_recheck.json" "${ITEM}" "${UNBLOCK_LOGIN}" "${recheck_head}")"
	if [ "${recheck_marker_state}" != "ok" ]; then
		unblock_log "${log_prefix} outcome=skip reason=block_state_changed detail=watchdog_marker_$(printf '%s' "${recheck_marker_state}" | tr -cd 'a-z_' | cut -c1-20)"
		return 1
	fi
	# The verdict was made for one marker (kind, fingerprint, head): a newer
	# marker for another stall or head is not that verdict's stall.
	recheck_ref="$(unblock_watchdog_marker_ref "${RUNTIME_DIR}/item_comments_watchdog_recheck.json" "${ITEM}" "${UNBLOCK_LOGIN}")"
	if [ -z "${recheck_ref}" ] || [ "${recheck_ref}" != "${watchdog_marker_ref:-}" ]; then
		unblock_log "${log_prefix} outcome=skip reason=block_state_changed detail=watchdog_marker_changed"
		return 1
	fi
	# A kind-2 marker (dedicated phase past its budget) holds only while the
	# item still carries the phase label the marker was issued for: its fp is
	# sha1("2|phase_budget_exceeded|<label>")[:12] (scripts/pipeline_watchdog.py
	# fingerprint), so a phase that moved on during the judge run (validating ->
	# validation-fixing) is no longer that stall. Kinds 3 and 4 stay bound to
	# the head above.
	read -r recheck_marker_kind recheck_marker_fp _ <<< "${recheck_ref}"
	if [ "${recheck_marker_kind}" = "2" ]; then
		while IFS= read -r recheck_label; do
			case "${recheck_label}" in
				"ai:validating"|"ai:validation-fixing"|"ai:security-pass"|"ai:security-pass-fixing"|"ai:implementation-failed"|"ai:waiting-on-dependency") ;;
				*) continue ;;
			esac
			[ "$(printf '2|phase_budget_exceeded|%s' "${recheck_label}" | sha1sum | cut -c1-12)" != "${recheck_marker_fp}" ] || recheck_phase_ok="true"
		done < <(jq -r '.labels[]?.name // empty' "${RUNTIME_DIR}/item_watchdog_recheck.json" 2>/dev/null || true)
		if [ "${recheck_phase_ok}" != "true" ]; then
			unblock_log "${log_prefix} outcome=skip reason=block_state_changed detail=watchdog_phase_moved"
			return 1
		fi
	fi
	return 0
}

# Issue #11007: an issue whose newest trusted wait is a pending heal
# `already-fixed` release wait (orchestrate_lib.heal_release_wait_pending_marker:
# an AI_DEPENDENCY_WAIT_V1 fix marker from the pipeline login, no later
# resume, switch-off or trusted /approved|/answer|/reclarify, and `since`
# within DEPENDENCY_WAIT_ESCALATE_DAYS, default 7) is not judged: the
# consumer's wrapper pin lacks the fix, so an operator_step or a fix-up would
# only run implement on the old pin again. Returns 0 (skip, nothing written)
# or 1 (judge as before). The wait label released on purpose
# (heal_release_wait_relabel_plan `released`, the stall-recovery rule) and an
# escalated wait past the age limit keep today's behaviour.
# API budget: no read when the wait label is on; one paginated
# `issues/<n>/events` read (gh_retry) only when the marker is pending and the
# label is absent. A failed import fails open (judge); an unreadable events
# read on a pending marker skips (bounded by the helper's age limit).
# Log: UNBLOCK_JUDGE item= op=heal_release_wait outcome=skip reason=pending|events_unavailable phase=
#      UNBLOCK_JUDGE item= op=heal_release_wait outcome=judge reason=released|support_missing
unblock_heal_release_wait_check()
{
	local events_file="${1:-}"
	unblock_py - "${SUPPORT_DIR}/scripts" "${RUNTIME_DIR}/item_comments.json" "${RUNTIME_DIR}/labels.json" \
		"${UNBLOCK_LOGIN}" "$(unblock_now)" "${events_file}" 2>/dev/null <<'PY'
import json
import sys
from datetime import datetime, timezone

scripts, comments_path, labels_path, login, now_raw, events_path = sys.argv[1:7]
sys.path.insert(0, scripts)
from orchestrate_lib import HEAL_RELEASE_WAIT_LABEL, heal_release_wait_pending_marker, heal_release_wait_relabel_plan

now = datetime.fromisoformat(now_raw.replace("Z", "+00:00"))
if now.tzinfo is None:
	now = now.replace(tzinfo=timezone.utc)
with open(comments_path, encoding="utf-8") as handle:
	comments = json.load(handle)
with open(labels_path, encoding="utf-8") as handle:
	labels = json.load(handle)
# No max_age_days: DEPENDENCY_WAIT_ESCALATE_DAYS bounds the skip (#11007 Q1=A).
marker = heal_release_wait_pending_marker(comments, login, now)
if marker is None:
	print("none -")
	sys.exit(0)
phase = marker.get("phase") if marker.get("phase") in ("implement", "plan") else "unknown"
if events_path:
	try:
		with open(events_path, encoding="utf-8") as handle:
			events = json.load(handle)
	except (OSError, ValueError):
		events = None
	decision, _strip = heal_release_wait_relabel_plan(events, login, marker, labels)
	print(f"{decision} {phase}")
elif isinstance(labels, list) and HEAL_RELEASE_WAIT_LABEL in labels:
	# Empty events: only the label rule (the item moved to another phase) can release it.
	decision, _strip = heal_release_wait_relabel_plan([], login, marker, labels)
	print(f"{'released' if decision == 'released' else 'pending'} {phase}")
else:
	print(f"need_events {phase}")
PY
}

unblock_heal_release_wait_skip()
{
	local result decision phase events_file="${RUNTIME_DIR}/item_events.json"
	# Cheap pre-check: no trusted comment mentions the wait marker, nothing to do.
	jq -e --arg login "${UNBLOCK_LOGIN}" 'type == "array" and any(.[];
		((.user.login // "") | ascii_downcase) == ($login | ascii_downcase)
		and ((.body // "") | type == "string" and contains("AI_DEPENDENCY_WAIT_V1")))' \
		"${RUNTIME_DIR}/item_comments.json" >/dev/null 2>&1 || return 1
	result="$(unblock_heal_release_wait_check "" || true)"
	read -r decision phase <<< "${result}"
	if [ "${decision:-}" = "need_events" ]; then
		# §14 audit (#11007): this read departs from the issue's "no new
		# per-item API call" on purpose. The calls already in this path were
		# checked: the item read (item.json / labels.json) has only the current
		# labels, and the item comments read has no label history. Neither can
		# tell a deliberate removal of the wait label (heal_release_wait_relabel_plan
		# `released`, AC2) from a park whose label add failed. The read runs only
		# with a pending marker and the wait label absent; with the label on,
		# the label rule decides without any read.
		if ! gh_retry gh api --paginate "repos/${REPOSITORY}/issues/${ITEM}/events?per_page=100" 2>/dev/null | jq -s 'add // []' > "${events_file}" 2>/dev/null \
			|| ! jq -e 'type == "array"' "${events_file}" >/dev/null 2>&1; then
			unblock_log "item=${ITEM} op=heal_release_wait outcome=skip reason=events_unavailable phase=${phase:-unknown}"
			return 0
		fi
		result="$(unblock_heal_release_wait_check "${events_file}" || true)"
		read -r decision phase <<< "${result}"
	fi
	case "${decision:-}" in
		none)
			return 1
			;;
		pending|relabel)
			unblock_log "item=${ITEM} op=heal_release_wait outcome=skip reason=pending phase=${phase:-unknown}"
			return 0
			;;
		unreadable)
			unblock_log "item=${ITEM} op=heal_release_wait outcome=skip reason=events_unavailable phase=${phase:-unknown}"
			return 0
			;;
		released)
			unblock_log "item=${ITEM} op=heal_release_wait outcome=judge reason=released"
			return 1
			;;
		*)
			unblock_log "item=${ITEM} op=heal_release_wait outcome=judge reason=support_missing"
			return 1
			;;
	esac
}

# Issue #11273: true when the trusted V2 state (written by
# unblock_trusted_project_status) shows the integration lifetime-cap failure.
# Local files only, no API call.
unblock_integration_cap_state_matches()
{
	local cap_state="${RUNTIME_DIR}/project_state_trusted.json"
	[ "${ITEM_KIND}" = "project" ] && [ -s "${cap_state}" ] || return 1
	# Same three facts as integration_cap_route in scripts/unblock_actions.py,
	# so a hold is never retired for a state the route then declines.
	jq -e '.status == "failed" and .integration_sync_status == "failed" and ((.integration_sync_last_error // "") | type == "string" and test("^lifetime dispatch cap \\([0-9]{1,6}\\) reached$"))' \
		"${cap_state}" >/dev/null 2>&1
}

# Issue #11273: refresh the integration-cap park comment (its last line is
# `<!-- ai:unblock-wait:v1 item=<n> reason=integration_cap_parked -->`, written
# by unblock_actions.py park()) so its updatedAt restarts scripts/unblock_scan.py's
# recent_verdict throttle: a parked project is re-dispatched once per
# --marker-hours, not on every tick. $1=true looks only after the newest
# trusted state comment (a new cap is a new park). One PATCH; returns 1 when
# no park comment is found (nothing written). A failed PATCH is logged only.
unblock_integration_cap_park_refresh()
{
	local cap_after="${1:-false}" cap_marker="<!-- ai:unblock-wait:v1 item=${ITEM} reason=integration_cap_parked -->" cap_park_id=""
	cap_park_id="$(jq -r --arg login "${UNBLOCK_LOGIN}" --arg marker "${cap_marker}" --argjson after "${cap_after}" '
		[.[] | select((.user.login // "") == $login)] as $trusted
		| (if $after then ([$trusted | to_entries[] | select((.value.body // "") | test("^<!-- ORCHESTRATOR_STATE_V[12]")) | .key] | last // -1) else -1 end) as $state_idx
		| [$trusted | to_entries[] | select(.key > $state_idx) | .value
			| select(((.body // "") | split("\n") | map(gsub("^\\s+|\\s+$"; "")) | map(select(length > 0)) | last // "") == $marker)
			| .id] | last // empty' "${RUNTIME_DIR}/item_comments.json" 2>/dev/null | head -n 1 || true)"
	[[ "${cap_park_id}" =~ ^[1-9][0-9]*$ ]] || return 1
	jq -r --argjson id "${cap_park_id}" '[.[] | select(.id == $id) | (.body // "")] | first // ""' \
		"${RUNTIME_DIR}/item_comments.json" 2>/dev/null \
		| grep -v -e '^<!-- ai:unblock-wait:v1 ' -e '^Still parked for a person; last checked ' \
		> "${RUNTIME_DIR}/integration_cap_park_body.txt" || true
	# An unreadable body must not be replaced by the marker alone: the files
	# and the merge command would be lost for good (later refreshes rebuild
	# from this body). The park comment was found, so the caller posts nothing.
	# A body of blank lines only counts as unreadable too (not just an empty file).
	if ! grep -q '[^[:space:]]' "${RUNTIME_DIR}/integration_cap_park_body.txt" 2>/dev/null; then
		# Rebuild the files and the merge from the trusted state (local files
		# only, no API call) so the PATCH still restarts the scan throttle; with
		# no trusted text either, the comment is left unchanged.
		local cap_rebuilt_text=""
		cap_rebuilt_text="$(unblock_integration_cap_hold_text)"
		if [ -z "${cap_rebuilt_text}" ]; then
			unblock_log "item=${ITEM} op=integration_cap_park_refresh outcome=skip reason=park_body_unreadable"
			return 0
		fi
		unblock_log "item=${ITEM} op=integration_cap_park_refresh outcome=rebuilt reason=park_body_unreadable"
		printf 'This project hit the integration lifetime dispatch cap and is parked for a person.\n\n%s\n' "${cap_rebuilt_text}" \
			> "${RUNTIME_DIR}/integration_cap_park_body.txt"
	fi
	# Trailing blank lines are dropped so repeated refreshes do not grow the body.
	unblock_patch_comment "${cap_park_id}" "$(cat "${RUNTIME_DIR}/integration_cap_park_body.txt")
Still parked for a person; last checked $(unblock_now).

${cap_marker}" || unblock_log "item=${ITEM} op=integration_cap_park_refresh outcome=failed"
	return 0
}

# Issue #11273 (re-issue of #11203): integration lifetime-cap route.
#
# A project that integration self-healing ended at INTEGRATION_CONFLICT_LIFETIME_MAX
# (trusted V2 state: status failed, integration_sync_status failed,
# integration_sync_last_error "lifetime dispatch cap (<n>) reached") is decided
# by the host, never by the model: scripts/unblock_actions.py
# integration-cap-route picks a `retry_budget` verdict (the integration PR now
# merges without conflicts; its reset posts `/judge_resume --reset-recovery`,
# whose round resets the poller's lifetime counter once), a `pr_mergeable`
# wait naming the conflicting files and the exact merge, or a park in the
# needs-human digest. It never yields an `operator_step`.
#
# $1: project_failed_substituted (the stop came from the trusted V2 state).
# API budget (§14): one pull request read through unblock_hold_condition
# pr_mergeable, only for a lifetime-cap item. Returns 0 when it wrote
# RUNTIME_DIR/verdict_raw.json (validated and recorded like a model verdict),
# 2 when it handled the item itself (a park), or failed: the item stays failed
# and the next run retries, so it fails closed instead of asking the model;
# 1 when it does not apply. Log: UNBLOCK_JUDGE ... op=integration_cap_route.
unblock_integration_cap_route()
{
	local cap_substituted="${1:-false}" cap_state="${RUNTIME_DIR}/project_state_trusted.json"
	local cap_out="${RUNTIME_DIR}/integration_cap_route.json" cap_facts="${RUNTIME_DIR}/integration_cap_pr.json"
	local cap_ops="${RUNTIME_DIR}/integration_cap_ops.json" cap_pr="" cap_route="" cap_reason=""
	rm -f "${cap_out}" "${cap_ops}" 2>/dev/null || true
	# A park adds ai:needs-human, so the next run's stop is `needs-human` (from
	# the label) rather than the substituted `project-failed`. A lifetime-capped
	# project parked that way stays with a person: never ask the model, which
	# could answer with the placeholder operator_step this route exists to
	# avoid. The trusted state is read from the comments already fetched.
	if [ "${ITEM_KIND}" = "project" ] && [ "${ITEM_STOP}" = "needs-human" ]; then
		if unblock_trusted_project_status "${RUNTIME_DIR}/item_comments.json" "${cap_state}" >/dev/null 2>&1 \
			&& unblock_integration_cap_state_matches; then
			# Restart the scan throttle; a project parked without a park comment
			# (labelled by hand, say) gets one note carrying the marker instead.
			if ! unblock_integration_cap_park_refresh false; then
				# The note names the conflicting files and the exact merge (local
				# files only, no API call): a park whose comment POST failed after
				# its needs_human op, or a hand-added label, has no other text.
				local cap_note_text=""
				cap_note_text="$(unblock_integration_cap_hold_text)"
				gh api "repos/${REPOSITORY}/issues/${ITEM}/comments" -f body="This project hit the integration lifetime dispatch cap and is parked for a person (\`ai:needs-human\`); the unblock judge does not decide it again while it stays parked.${cap_note_text:+

${cap_note_text}
}
Still parked for a person; last checked $(unblock_now).

<!-- ai:unblock-wait:v1 item=${ITEM} reason=integration_cap_parked -->" >/dev/null 2>&1 \
					|| unblock_log "item=${ITEM} op=integration_cap_park_refresh outcome=failed"
			fi
			unblock_log "item=${ITEM} kind=project stop=needs-human op=integration_cap_route outcome=park reason=needs_human_parked"
			return 2
		fi
		return 1
	fi
	[ "${ITEM_KIND}" = "project" ] && [ "${ITEM_STOP}" = "project-failed" ] || return 1
	[ "${cap_substituted}" = "true" ] && [ -s "${cap_state}" ] || return 1
	# Cheap pre-check: only the lifetime-cap failure reads the PR.
	unblock_integration_cap_state_matches || return 1
	cap_pr="$(jq -r '.final_merge_pr // "" | tostring' "${cap_state}" 2>/dev/null | head -n 1 || true)"
	rm -f "${cap_facts}" 2>/dev/null || true
	if [[ "${cap_pr}" =~ ^[1-9][0-9]{0,8}$ ]]; then
		# The condition read writes the PR facts (merged, state, mergeable, base).
		unblock_hold_condition pr_mergeable "${cap_pr}" >/dev/null || true
	fi
	[ -s "${cap_facts}" ] || echo '{}' > "${cap_facts}"
	if ! unblock_py "${SUPPORT_DIR}/scripts/unblock_actions.py" integration-cap-route --context-file "${RUNTIME_DIR}/context.json" \
		--state-file "${cap_state}" --pr-facts-file "${cap_facts}" --decision-file "${RUNTIME_DIR}/decision.json" > "${cap_out}" 2>/dev/null \
		|| ! jq -e 'type == "object" and ((.route // "") | IN("none", "resume", "hold", "park"))' "${cap_out}" >/dev/null 2>&1; then
		unblock_log "item=${ITEM} kind=project stop=project-failed op=integration_cap_route outcome=error reason=route_failed"
		return 2
	fi
	cap_route="$(jq -r '.route' "${cap_out}")"
	cap_reason="$(jq -r '.reason // ""' "${cap_out}" | tr -cd 'a-z_' | cut -c1-60)"
	case "${cap_route}" in
		none)
			unblock_log "item=${ITEM} kind=project stop=project-failed op=integration_cap_route outcome=none reason=${cap_reason:-none}"
			return 1
			;;
		resume|hold)
			if ! jq -e '.verdict | type == "object" and (.verdict | IN("retry_budget", "wait"))' "${cap_out}" >/dev/null 2>&1 \
				|| ! jq '.verdict' "${cap_out}" > "${RUNTIME_DIR}/verdict_raw.json" 2>/dev/null; then
				unblock_log "item=${ITEM} kind=project stop=project-failed op=integration_cap_route outcome=error reason=verdict_missing"
				return 2
			fi
			unblock_log "item=${ITEM} kind=project stop=project-failed op=integration_cap_route outcome=${cap_route} reason=${cap_reason:-none} pr=${cap_pr:-none} verdict=$(jq -r '.verdict' "${RUNTIME_DIR}/verdict_raw.json")"
			return 0
			;;
	esac
	# park: a comment with the merge text, then the needs-human digest.
	if ! jq -e '(.ops | type) == "array" and all(.ops[]; .op | IN("comment", "needs_human", "telegram"))' "${cap_out}" >/dev/null 2>&1 \
		|| ! jq '{ops: .ops}' "${cap_out}" > "${cap_ops}" 2>/dev/null; then
		unblock_log "item=${ITEM} kind=project stop=project-failed op=integration_cap_route outcome=error reason=park_ops_invalid"
		return 2
	fi
	# A park comment (its last line is the integration_cap_parked marker)
	# posted after the newest trusted state comment: already parked, so a scan
	# of a still-failed project does not post it again, and the marker is
	# refreshed so the scan waits --marker-hours before the next run (a new cap
	# writes a new state comment, so a new park is posted). The park comment is
	# the last op, so it exists only once the park op succeeded.
	if unblock_integration_cap_park_refresh true; then
		unblock_log "item=${ITEM} kind=project stop=project-failed op=integration_cap_route outcome=park reason=already_parked"
		return 2
	fi
	if ! unblock_run_ops "${cap_ops}" "${cap_substituted}"; then
		unblock_log "item=${ITEM} kind=project stop=project-failed op=integration_cap_route outcome=error reason=park_ops_failed"
		return 2
	fi
	unblock_log "item=${ITEM} kind=project stop=project-failed op=integration_cap_route outcome=park reason=${cap_reason:-none} pr=${cap_pr:-none}"
	return 2
}

# Issue #11513: re-arm the integration conflict resolver while a lifetime-cap
# pr_mergeable hold is open. Once per new default-branch head (the base
# branch's tip; the PR's base.sha from the condition read when that read
# fails), at most INTEGRATION_CONFLICT_REARM_PER_HEAD
# (default 2, clamped 1..5) review dispatches, at most one per judge run, and
# never on the head the resolver already failed on
# (integration_conflict_episode_base_sha). The budget is a
# `<!-- ai:integration-rearm:v1 main_sha=<sha> attempts=<n> -->` line inside
# the trusted hold comment, above the hold marker (which stays the last line),
# written by the hold refresh PATCH before the dispatch (claim first, then act).
# API budget (§14): beyond the hold's PR read, one `git/ref/heads/<base_ref>`
# read per judge run, made only for a lifetime-capped project with an unmet
# pr_mergeable hold and the switch on; one workflow dispatch through the
# existing dispatch_review op per re-arm.
# Log: INTEGRATION_CONFLICT_REARM project=<n> pr=<n> main_sha=<sha|none>
#   outcome=dispatched|resolved|failed|skipped reason=<token>
UNBLOCK_REARM_DECISION=""
UNBLOCK_REARM_REASON=""
UNBLOCK_REARM_SHA=""
UNBLOCK_REARM_MARKER=""

unblock_integration_rearm_enabled()
{
	local rearm_switch="${INTEGRATION_CONFLICT_REARM_ENABLED:-true}"
	case "${rearm_switch,,}" in
		""|true) return 0 ;;
		false) return 1 ;;
	esac
	echo "::warning::INTEGRATION_CONFLICT_REARM_ENABLED is not true or false; the integration conflict re-arm stays off."
	return 1
}

unblock_integration_rearm_log()
{
	echo "INTEGRATION_CONFLICT_REARM project=${ITEM} pr=$1 main_sha=${2:-none} outcome=$3 reason=$4"
}

# The trusted hold comment's body (id $1) into $2, from the comments already
# fetched (the same set unblock_latest_hold reads). Empty when unreadable.
unblock_integration_rearm_hold_body()
{
	: > "$2" 2>/dev/null || return 0
	[[ "$1" =~ ^[1-9][0-9]*$ ]] || return 0
	jq -r --argjson id "$1" --arg login "${UNBLOCK_LOGIN}" \
		'[.[] | select(.id == $id and (.user.login // "") == $login) | (.body // "")] | first // ""' \
		"${RUNTIME_DIR}/item_comments.json" > "$2" 2>/dev/null || : > "$2"
}

# The last well-formed re-arm marker line in the hold comment $1 (empty if none).
unblock_integration_rearm_previous_marker()
{
	local rearm_body_file="${RUNTIME_DIR}/integration_rearm_hold_body.txt"
	unblock_integration_rearm_hold_body "$1" "${rearm_body_file}"
	tr -d '\r' < "${rearm_body_file}" 2>/dev/null \
		| sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' \
		| grep -E '^<!-- ai:integration-rearm:v1 main_sha=[0-9a-f]{40} attempts=[0-9]{1,2} -->$' | tail -n 1 || true
}

# Decide for hold id $1. Sets UNBLOCK_REARM_DECISION (dispatch|skip),
# UNBLOCK_REARM_REASON, UNBLOCK_REARM_SHA and UNBLOCK_REARM_MARKER (the line
# the refresh PATCH writes; the previous one on a skip that keeps it). Never
# fails: a decide error is a skip with reason=decide_failed.
unblock_integration_rearm_decide()
{
	local rearm_hold_id="$1" rearm_out="${RUNTIME_DIR}/integration_rearm.json"
	local rearm_body_file="${RUNTIME_DIR}/integration_rearm_hold_body.txt" rearm_facts="${RUNTIME_DIR}/integration_cap_pr.json"
	local rearm_marker=""
	UNBLOCK_REARM_DECISION="skip"
	UNBLOCK_REARM_REASON=""
	UNBLOCK_REARM_SHA=""
	UNBLOCK_REARM_MARKER="$(unblock_integration_rearm_previous_marker "${rearm_hold_id}")"
	if ! unblock_integration_rearm_enabled; then
		UNBLOCK_REARM_REASON="disabled"
		return 0
	fi
	[ -s "${rearm_facts}" ] || echo '{}' > "${rearm_facts}"
	rm -f "${rearm_out}" 2>/dev/null || true
	# Key the head on the base branch's current tip, which is what the poller
	# records as integration_conflict_episode_base_sha; the PR object's base.sha
	# can lag while nothing pushes the integration head. §14: the hold's PR read
	# in unblock_hold_condition was audited and carries no branch-tip field, so
	# one ref read is made here, only for a lifetime-capped project with an unmet
	# pr_mergeable hold and the switch on. A failed or malformed read falls back
	# to the PR's base.sha (fail open).
	local rearm_base_ref="" rearm_tip="" rearm_decide_facts="${RUNTIME_DIR}/integration_rearm_facts.json"
	cp -f -- "${rearm_facts}" "${rearm_decide_facts}" 2>/dev/null || echo '{}' > "${rearm_decide_facts}"
	rearm_base_ref="$(jq -r '.base_ref // "" | strings' "${rearm_facts}" 2>/dev/null || true)"
	if [[ "${rearm_base_ref}" =~ ^[A-Za-z0-9._/-]{1,200}$ ]] && [[ "${rearm_base_ref}" != *..* ]]; then
		rearm_tip="$(gh api "repos/${REPOSITORY}/git/ref/heads/${rearm_base_ref}" --jq '.object.sha' 2>/dev/null)" || rearm_tip=""
		rearm_tip="$(printf '%s' "${rearm_tip}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')"
		if [[ "${rearm_tip}" =~ ^[0-9a-f]{40}$ ]]; then
			jq --arg tip "${rearm_tip}" '. + {base_sha: $tip}' "${rearm_facts}" > "${rearm_decide_facts}" 2>/dev/null \
				|| cp -f -- "${rearm_facts}" "${rearm_decide_facts}" 2>/dev/null || true
		fi
	fi
	# The fallback base.sha can lag: when the tip read failed and the budget
	# marker names another head, deciding on it would switch heads and reset the
	# single-slot budget, so skip (base_unknown, marker kept) until a read works.
	if ! [[ "${rearm_tip}" =~ ^[0-9a-f]{40}$ ]] && [[ "${UNBLOCK_REARM_MARKER}" =~ main_sha=([0-9a-f]{40}) ]] \
		&& [ "${BASH_REMATCH[1]}" != "$(jq -r '.base_sha // "" | strings | ascii_downcase' "${rearm_facts}" 2>/dev/null)" ]; then
		jq '. + {base_sha: ""}' "${rearm_facts}" > "${rearm_decide_facts}" 2>/dev/null || echo '{}' > "${rearm_decide_facts}"
	fi
	if ! unblock_py "${SUPPORT_DIR}/scripts/unblock_actions.py" integration-rearm-decide \
		--state-file "${RUNTIME_DIR}/project_state_trusted.json" --pr-facts-file "${rearm_decide_facts}" \
		--hold-body-file "${rearm_body_file}" --per-head "${INTEGRATION_CONFLICT_REARM_PER_HEAD:-2}" > "${rearm_out}" 2>/dev/null \
		|| ! jq -e 'type == "object" and ((.decision // "") | IN("dispatch", "skip"))' "${rearm_out}" >/dev/null 2>&1; then
		UNBLOCK_REARM_REASON="decide_failed"
		return 0
	fi
	UNBLOCK_REARM_DECISION="$(jq -r '.decision' "${rearm_out}")"
	UNBLOCK_REARM_REASON="$(jq -r '.reason // ""' "${rearm_out}" | tr -cd 'a-z_' | cut -c1-40)"
	UNBLOCK_REARM_SHA="$(jq -r '.main_sha // ""' "${rearm_out}" | tr -cd '0-9a-f' | cut -c1-40)"
	[[ "${UNBLOCK_REARM_SHA}" =~ ^[0-9a-f]{40}$ ]] || UNBLOCK_REARM_SHA=""
	rearm_marker="$(jq -r '.marker // ""' "${rearm_out}")"
	if [[ "${rearm_marker}" =~ ^\<\!--\ ai:integration-rearm:v1\ main_sha=[0-9a-f]{40}\ attempts=[0-9]{1,2}\ --\>$ ]]; then
		UNBLOCK_REARM_MARKER="${rearm_marker}"
	elif [ "${UNBLOCK_REARM_DECISION}" = "dispatch" ]; then
		# A dispatch is claimed by its marker; without one it never runs.
		UNBLOCK_REARM_DECISION="skip"
		UNBLOCK_REARM_REASON="decide_failed"
	fi
	return 0
}

# Act on the decision once the refresh PATCH ran ($2 = true when it
# succeeded) for PR $1: dispatch only after a successful claim, then log once.
# Never changes the hold outcome.
unblock_integration_rearm_act()
{
	local rearm_pr="$1" rearm_claimed="$2" rearm_ops="${RUNTIME_DIR}/integration_rearm_ops.json"
	if [ "${UNBLOCK_REARM_DECISION}" != "dispatch" ]; then
		unblock_integration_rearm_log "${rearm_pr}" "${UNBLOCK_REARM_SHA}" skipped "${UNBLOCK_REARM_REASON:-none}"
		return 0
	fi
	if [ "${rearm_claimed}" != "true" ]; then
		unblock_integration_rearm_log "${rearm_pr}" "${UNBLOCK_REARM_SHA}" failed claim_failed
		return 0
	fi
	if ! [[ "${rearm_pr}" =~ ^[1-9][0-9]{0,8}$ ]] \
		|| ! jq -n --argjson pr "${rearm_pr}" '{ops: [{op: "dispatch_review", pr: $pr}]}' > "${rearm_ops}" 2>/dev/null \
		|| ! unblock_run_ops "${rearm_ops}"; then
		# The attempt stays counted, so the per-head budget stays bounded.
		unblock_integration_rearm_log "${rearm_pr}" "${UNBLOCK_REARM_SHA}" failed dispatch_failed
		return 0
	fi
	unblock_integration_rearm_log "${rearm_pr}" "${UNBLOCK_REARM_SHA}" dispatched "${UNBLOCK_REARM_REASON:-new_head}"
	return 0
}

# Issue #11273: the conflicting files and the exact merge for a pr_mergeable
# hold refresh, from the trusted state and the PR facts the condition check
# just wrote. No API call; prints nothing when they are unavailable.
unblock_integration_cap_hold_text()
{
	local cap_state="${RUNTIME_DIR}/project_state_trusted.json" cap_facts="${RUNTIME_DIR}/integration_cap_pr.json"
	[ "${ITEM_KIND}" = "project" ] && [ -s "${cap_state}" ] || return 0
	[ -s "${cap_facts}" ] || echo '{}' > "${cap_facts}"
	echo '{"allowed": []}' > "${RUNTIME_DIR}/integration_cap_hint_decision.json"
	# The route answers only for stop `project-failed`; a needs-human parked
	# project (stop from the label) still gets the text from a context copy.
	jq '.stop = "project-failed"' "${RUNTIME_DIR}/context.json" > "${RUNTIME_DIR}/integration_cap_hint_context.json" 2>/dev/null || return 0
	unblock_py "${SUPPORT_DIR}/scripts/unblock_actions.py" integration-cap-route --context-file "${RUNTIME_DIR}/integration_cap_hint_context.json" \
		--state-file "${cap_state}" --pr-facts-file "${cap_facts}" --decision-file "${RUNTIME_DIR}/integration_cap_hint_decision.json" 2>/dev/null \
		| jq -r '.merge_text // "" | strings' 2>/dev/null | head -n 1 || true
}

unblock_main()
{
	local now stop_json fp verdict_name round marker_line comment_body terminal ops_file wait
	UNBLOCK_PROTECTED_REJECTION_LOADED=""
	local project_failed_substituted="false" project_status="" watchdog_stall_substituted="false" watchdog_marker_state="" watchdog_marker_ref=""
	if [ "${UNBLOCK_JUDGE_ENABLED:-true}" = "false" ]; then
		unblock_log "item=${ITEM:-} outcome=skip reason=disabled"
		return 0
	fi
	if [ -z "${REPOSITORY:-}" ] || ! [[ "${ITEM:-}" =~ ^[1-9][0-9]*$ ]]; then
		unblock_log "item=${ITEM:-} outcome=skip reason=missing_input"
		return 0
	fi
	now="$(unblock_now)"
	UNBLOCK_LOGIN="$(gh_retry gh api user --jq '.login' 2>/dev/null || true)"
	if ! [[ "${UNBLOCK_LOGIN}" =~ ^[A-Za-z0-9][A-Za-z0-9-]*(\[bot\])?$ ]]; then
		unblock_log "item=${ITEM} outcome=skip reason=login_unavailable"
		return 0
	fi
	if ! gh_retry gh api "repos/${REPOSITORY}/issues/${ITEM}" > "${RUNTIME_DIR}/item.json" 2>/dev/null \
		|| ! jq -e '.number' "${RUNTIME_DIR}/item.json" >/dev/null 2>&1; then
		unblock_log "item=${ITEM} outcome=skip reason=item_unreadable"
		return 0
	fi
	if [ "$(jq -r '.state' "${RUNTIME_DIR}/item.json")" != "open" ]; then
		unblock_log "item=${ITEM} outcome=skip reason=closed"
		return 0
	fi
	jq -c '[.labels[]?.name]' "${RUNTIME_DIR}/item.json" > "${RUNTIME_DIR}/labels.json"
	if jq -e 'index("ai:orchestrator-tracking")' "${RUNTIME_DIR}/labels.json" >/dev/null 2>&1; then
		ITEM_KIND="project"
	elif jq -e '.pull_request' "${RUNTIME_DIR}/item.json" >/dev/null 2>&1; then
		ITEM_KIND="pr"
	else
		ITEM_KIND="issue"
	fi
	if ! unblock_fetch_comments "${ITEM}" "${RUNTIME_DIR}/item_comments.json"; then
		unblock_log "item=${ITEM} outcome=skip reason=comments_unavailable"
		return 0
	fi
	# Issue #11007: a pending heal release wait gets no verdict, fix-up or
	# operator step (before the fix-up follow-up, holds and the model call).
	if [ "${ITEM_KIND}" = "issue" ] && unblock_heal_release_wait_skip; then
		return 0
	fi

	# The project an item belongs to, and a PR's linked issue.
	local tracking="" linked="" finding="" body_text pr_json="" head_sha="" head_ref="" head_repo="" binding_issue=""
	local pr_trusted="false" pr_author="" pr_assoc="" pr_head_repo="" untrusted_project_pr="false" chain_title=""
	body_text="$(jq -r '.body // ""' "${RUNTIME_DIR}/item.json")"
	if [ "${ITEM_KIND}" = "issue" ]; then
		finding="$(jq -r '(.body // "") | [match("<!-- ai:security-finding:([^>]+) -->").captures[0].string] | first // "" | gsub("^\\s+|\\s+$"; "")' "${RUNTIME_DIR}/item.json")"
	fi
	if [ "${ITEM_KIND}" = "project" ]; then
		tracking="${ITEM}"
	elif [ "${ITEM_KIND}" = "issue" ] && jq -e 'index("ai:orchestrator-managed")' "${RUNTIME_DIR}/labels.json" >/dev/null 2>&1; then
		tracking="$(printf '%s\n' "${body_text}" | sed -n 's/^[[:space:]]*-\{0,1\}[[:space:]]*\(\*\*\)\{0,1\}Tracking issue:\(\*\*\)\{0,1\}[[:space:]]*#\([0-9][0-9]*\)[[:space:]]*$/\3/p' | head -n1)"
		binding_issue="${ITEM}"
	fi
	if [ "${ITEM_KIND}" = "pr" ]; then
		# PR body references are untrusted; project binding also requires a
		# same-repository head and trusted project-state membership below.
		pr_json="$(gh api "repos/${REPOSITORY}/pulls/${ITEM}" 2>/dev/null || true)"
		if ! jq -e --argjson item "${ITEM}" '.number == $item and (.base.ref | type == "string")' <<< "${pr_json}" >/dev/null 2>&1; then
			unblock_log "item=${ITEM} outcome=skip reason=pr_unreadable"
			return 0
		fi
		head_sha="$(jq -r '.head.sha // ""' <<< "${pr_json}")"
		head_ref="$(jq -r '.head.ref // ""' <<< "${pr_json}")"
		pr_author="$(jq -r '.user.login // ""' <<< "${pr_json}")"
		pr_assoc="$(jq -r '.author_association // ""' <<< "${pr_json}")"
		pr_head_repo="$(jq -r '.head.repo.full_name // ""' <<< "${pr_json}")"
		if jq -e --arg repo "${REPOSITORY}" --arg login "${UNBLOCK_LOGIN}" '
			(.head.repo.full_name | type == "string")
			and ((.head.repo.full_name | ascii_downcase) == ($repo | ascii_downcase))
			and (.user.login | strings | test("^[A-Za-z0-9][A-Za-z0-9-]*(\\[bot\\])?$"))
			and (.head.sha | strings | test("^[0-9a-f]{40}([0-9a-f]{24})?$"))
			and ((.author_association | IN("OWNER", "MEMBER", "COLLABORATOR"))
				or .user.login == $login or .user.login == "github-actions[bot]")
		' <<< "${pr_json}" >/dev/null 2>&1; then
			pr_trusted="true"
		fi
		unblock_log "item=${ITEM} kind=pr op=pr_provenance trusted=${pr_trusted} head_repo=$(printf '%s' "${pr_head_repo}" | tr '\r\n' '  ') assoc=$(printf '%s' "${pr_assoc}" | tr '\r\n' '  ')"
		if [[ "$(jq -r '.base.ref' <<< "${pr_json}")" =~ ^orchestrator/project-([1-9][0-9]*)$ ]]; then
			if [ "${pr_trusted}" != "true" ]; then
				# Never bind an untrusted PR to project state; only its rejection may proceed.
				untrusted_project_pr="true"
			else
				tracking="${BASH_REMATCH[1]}"
				head_repo="$(jq -r '.head.repo.full_name // ""' <<< "${pr_json}")"
				if [ -z "${head_repo}" ] || [ "${head_repo,,}" != "${REPOSITORY,,}" ]; then
					unblock_log "item=${ITEM} outcome=skip reason=project_binding_unverified detail=fork_head"
					return 0
				fi
				if [[ ! "${head_ref}" =~ ^ai/issue-([1-9][0-9]*)$ ]]; then
					unblock_log "item=${ITEM} outcome=skip reason=project_binding_unverified detail=head_ref"
					return 0
				fi
				binding_issue="${BASH_REMATCH[1]}"
			fi
		fi
		linked="$(printf '%s\n' "${body_text}" | grep -oiE '\b(refs|closes|close|closed|fixes|fix|fixed|resolves|resolve|resolved)[[:space:]]+#[0-9]+' | head -n1 | grep -oE '[0-9]+' || true)"
		# Chain depth cap (unblock_ledger.py MAX_CHAIN_DEPTH): a PR title carries no chain
		# prefixes, so the title of the issue it implements is read from its
		# `ai/issue-<n>` head branch (never from the author-controlled body).
		# §15: no earlier call returns that issue (item.json is the PR), so
		# this is one GET per judged trusted PR (through gh_retry, CONSIST-001);
		# a failed read sends no title, is logged, and the PR's own title is
		# used as before. The title is cut to 400 codepoints inside jq, so a
		# multibyte character is never split.
		if [ "${pr_trusted}" = "true" ] && [[ "${head_ref}" =~ ^ai/issue-([1-9][0-9]*)$ ]]; then
			chain_title="$(gh_retry gh api "repos/${REPOSITORY}/issues/${BASH_REMATCH[1]}" --jq '(.title // "") | .[0:400]' 2>/dev/null | head -n 1 || true)"
			[ -n "${chain_title}" ] || unblock_log "item=${ITEM} op=chain_title issue=${BASH_REMATCH[1]} outcome=unavailable reason=read_failed"
		fi
	fi

	if ! stop_json="$(unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" stop --labels-json "$(cat "${RUNTIME_DIR}/labels.json")")"; then
		if [ "${ITEM_KIND}" = "project" ]; then
			if ! project_status="$(unblock_trusted_project_status "${RUNTIME_DIR}/item_comments.json" "${RUNTIME_DIR}/project_state_trusted.json")"; then
				unblock_log "item=${ITEM} kind=project outcome=skip reason=project_state_unverified"
				return 0
			fi
			if [ "${project_status}" != "failed" ]; then
				unblock_log "item=${ITEM} kind=project outcome=skip reason=project_not_failed status=$(printf '%s' "${project_status}" | tr -cd 'a-z_-' | cut -c1-40)"
				return 0
			fi
			project_failed_substituted="true"
			stop_json="$(unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" stop --project-failed)"
		else
			# #10796: a label-less item the pipeline watchdog routed here is
			# judged as `watchdog-stall`, only from the pipeline login's fresh
			# routing marker (bound to the current head for a PR).
			watchdog_marker_state="$(unblock_watchdog_marker_status "${RUNTIME_DIR}/item_comments.json" "${ITEM}" "${UNBLOCK_LOGIN}" "$([ "${ITEM_KIND}" = "pr" ] && printf '%s' "${head_sha}")")"
			# The watchdog's kill switch and dry-run also stop the judge from
			# acting on routing markers already posted (defaults match the
			# poller; the judge sees them only when its caller forwards them).
			if [ "${watchdog_marker_state}" = "ok" ] \
				&& { [ "$(printf '%s' "${PIPELINE_WATCHDOG_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" = "false" ] \
					|| [ "$(printf '%s' "${PIPELINE_WATCHDOG_DRY_RUN:-false}" | tr '[:upper:]' '[:lower:]')" = "true" ]; }; then
				unblock_log "item=${ITEM} kind=${ITEM_KIND} op=watchdog_marker outcome=rejected reason=watchdog_disabled"
				watchdog_marker_state="disabled"
			fi
			if [ "${watchdog_marker_state}" = "ok" ] \
				&& stop_json="$(unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" stop --labels-json "$(cat "${RUNTIME_DIR}/labels.json")" --watchdog-stall)"; then
				watchdog_stall_substituted="true"
				watchdog_marker_ref="$(unblock_watchdog_marker_ref "${RUNTIME_DIR}/item_comments.json" "${ITEM}" "${UNBLOCK_LOGIN}")"
				unblock_log "item=${ITEM} kind=${ITEM_KIND} outcome=watchdog_stop"
			else
				case "${watchdog_marker_state}" in
					untrusted|stale|wrong_head) unblock_log "item=${ITEM} kind=${ITEM_KIND} op=watchdog_marker outcome=rejected reason=watchdog_marker_${watchdog_marker_state}" ;;
				esac
				unblock_log "item=${ITEM} kind=${ITEM_KIND} outcome=skip reason=not_blocked"
				return 0
			fi
		fi
	fi
	ITEM_STOP="$(jq -r '.stop' <<< "${stop_json}")"

	local has_plan="false"
	if jq -e --arg login "${UNBLOCK_LOGIN}" 'any(.[]; ((.body // "") | test("(?im)^\\s*implementation\\s+plan\\b")) and (((.user.type // "") == "Bot") or ((.author_association // "") as $a | ["OWNER", "MEMBER", "COLLABORATOR"] | index($a)) or ((.user.login // "") == $login)))' \
		"${RUNTIME_DIR}/item_comments.json" >/dev/null 2>&1; then
		has_plan="true"
	fi
	# #9938: the PR head ref reaches the context only for a trusted PR, whose
	# head is verified same-repository; unblock_actions.py validates it again.
	local pr_context_head_ref="" pr_context_state="" pr_context_default_branch=""
	if [ "${pr_trusted}" = "true" ]; then
		pr_context_head_ref="${head_ref}"
		# #10383: from the pulls read above (no extra call); only with the switch
		# on, so the context is unchanged with it off. unblock_actions.py
		# validates both again; an unreadable value is absent (old routing).
		if unblock_fixup_head_routing_enabled; then
			pr_context_state="$(jq -r '.state // "" | strings' <<< "${pr_json}" 2>/dev/null | head -n 1 || true)"
			pr_context_default_branch="$(jq -r '.base.repo.default_branch // "" | strings' <<< "${pr_json}" 2>/dev/null | head -n 1 || true)"
		fi
	fi
	jq -n --arg repo "${REPOSITORY}" --arg kind "${ITEM_KIND}" --argjson item "${ITEM}" --arg stop "${ITEM_STOP}" \
		--slurpfile labels "${RUNTIME_DIR}/labels.json" --arg tracking "${tracking}" --arg linked "${linked}" --arg finding "${finding}" \
		--argjson has_plan "${has_plan}" --arg title "$(jq -r '.title // ""' "${RUNTIME_DIR}/item.json")" \
		--arg security_body "${body_text}" \
		--argjson pr_trusted "${pr_trusted}" --arg pr_author "${pr_author}" --arg pr_head_repo "${pr_head_repo}" --arg pr_head_sha "${head_sha}" \
		--arg pr_head_ref "${pr_context_head_ref}" \
		--arg pr_state "${pr_context_state}" --arg pr_default_branch "${pr_context_default_branch}" \
		--arg needs_human_digest "${NEEDS_HUMAN_DIGEST_ENABLED}" --arg chain_title "${chain_title}" \
		'{chain_title: (if $chain_title == "" then null else $chain_title end), needs_human_digest: (($needs_human_digest | ascii_downcase) != "false"), repo: $repo, kind: $kind, item: $item, stop: $stop, labels: $labels[0], tracking: (if $tracking == "" then null else ($tracking | tonumber) end), linked_issue: (if $linked == "" then null else ($linked | tonumber) end), has_plan: $has_plan, title: $title, security_finding_id: (if $finding == "" then null else $finding end), security_source_body: (if $kind == "issue" and ($labels[0] | index("ai:security")) != null then $security_body else null end), pr_trusted: $pr_trusted, pr_author: $pr_author, pr_head_repo: $pr_head_repo, pr_head_sha: $pr_head_sha, pr_head_ref: $pr_head_ref}
		+ (if $pr_state == "" then {} else {pr_state: $pr_state} end)
		+ (if $pr_default_branch == "" then {} else {pr_default_branch: $pr_default_branch} end)' \
		> "${RUNTIME_DIR}/context.json"
	# #9809: every later unblock_actions.py call reads context.json, so the
	# issue's open implementation PR reaches plan, followup, hold-followup
	# and regrant alike.
	unblock_resolve_implementation_pr
	# #10241 (G1): the issue's own open PRs, from the same GraphQL response.
	unblock_resolve_own_prs
	# #10881: the issue's cross-referenced PRs, from that response too.
	unblock_resolve_cross_ref_prs

	# A pending fix-up comes first (Q11): wait for it, or run its follow-up.
	local last_activity="" wait_id wait_fixup wait_state wait_at wait_updated fixup_json
	wait=""
	[ "${untrusted_project_pr}" = "true" ] || wait="$(unblock_latest_wait)"
	if [ -n "${wait}" ]; then
		read -r wait_id wait_fixup wait_state wait_at wait_updated <<< "${wait}"
		if [ "${wait_state}" = "done" ]; then
			last_activity="${wait_updated}"
		else
			fixup_json="$(gh api "repos/${REPOSITORY}/issues/${wait_fixup}" --jq '{state, state_reason, labels: [.labels[]?.name]}' 2>/dev/null || echo '{}')"
			if ! jq -e '.state == "open" or .state == "closed"' <<< "${fixup_json}" >/dev/null 2>&1; then
				unblock_log "item=${ITEM} fixup=${wait_fixup} outcome=skip reason=fixup_unavailable"
				return 0
			fi
			# A merged fix-up ends the wait. So does one the implement phase closed
			# as already implemented (no change needed, e.g. a verification-only
			# operator step), when its trusted success-no-op marker is present.
			local fixup_done_text="" fixup_noop_rc
			if jq -e '.state == "closed" and .state_reason == "completed" and (.labels | index("ai:merged") != null)' <<< "${fixup_json}" >/dev/null 2>&1; then
				fixup_done_text="merged"
			elif jq -e '.state == "closed" and .state_reason == "completed" and (.labels | index("ai:closed") != null)' <<< "${fixup_json}" >/dev/null 2>&1; then
				fixup_noop_rc=0
				unblock_fixup_success_noop "${wait_fixup}" || fixup_noop_rc=$?
				case "${fixup_noop_rc}" in
					0)
						fixup_done_text="closed as already implemented"
						unblock_log "item=${ITEM} fixup=${wait_fixup} op=fixup_done via=success_noop"
						;;
					2)
						# Unreadable comments: keep the wait open and retry next run
						# instead of spending a round on a transient read failure.
						unblock_log "item=${ITEM} fixup=${wait_fixup} outcome=skip reason=fixup_comments_unavailable"
						return 0
						;;
				esac
			fi
			if [ -n "${fixup_done_text}" ]; then
				# #7287: a fix-up filed for a descope / operator_step verdict that
				# followed an automation-path rejection must not resume the item
				# into the same guard; hand it to an operator instead.
				if unblock_protected_handoff_applies && unblock_protected_rejection_load \
					&& jq -e '.status == "ok"' "${RUNTIME_DIR}/protected_rejection.json" >/dev/null 2>&1; then
					local followup_run followup_verdict
					followup_run="$(jq -r '.run' "${RUNTIME_DIR}/protected_rejection.json")"
					followup_verdict="$(jq -r '.prior_handoff_verdict // ""' "${RUNTIME_DIR}/protected_rejection.json")"
					# A grant the current guard already accepts resumes the item
					# (as the deterministic exit below would) instead of a handoff.
					rm -f "${RUNTIME_DIR}/automation_rejection.json"
					if unblock_try_regrant; then
						if [ "${UNBLOCK_REGRANT_RESULT:-}" != "regranted" ]; then
							# A failed resume keeps the fix-up wait open, so the next
							# run checks the item again instead of a done wait hiding it.
							unblock_log "item=${ITEM} fixup=${wait_fixup} outcome=skip reason=followup_regrant_failed run=${followup_run}"
							return 0
						fi
						unblock_patch_comment "${wait_id}" "Fix-up #${wait_fixup} ${fixup_done_text}; the unblock judge re-checked the automation-path grant instead of posting a resume command.

<!-- ai:unblock-wait:v1 item=${ITEM} fixup=${wait_fixup} done -->" || true
						unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fixup=${wait_fixup} outcome=followup_regrant run=${followup_run}"
						return 0
					fi
					if jq -e '.handoff_pending == true' "${RUNTIME_DIR}/protected_rejection.json" >/dev/null 2>&1; then
						unblock_patch_comment "${wait_id}" "Fix-up #${wait_fixup} ${fixup_done_text}; this item is waiting for an operator (protected-path handoff), so no resume command was posted.

<!-- ai:unblock-wait:v1 item=${ITEM} fixup=${wait_fixup} done -->" || true
						unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fixup=${wait_fixup} outcome=skip reason=operator_handoff_pending run=${followup_run}"
						return 0
					fi
					if jq -e --arg run "${followup_run}" '.status == "none" and .reason == "already_regranted" and .run == $run' \
						"${RUNTIME_DIR}/automation_rejection.json" >/dev/null 2>&1; then
						# An earlier re-grant of this run posted its marker but its resume
						# failed: the guard already granted these paths, so retry the
						# resume below instead of asking an operator to grant them.
						unblock_log "item=${ITEM} fixup=${wait_fixup} op=regrant run=${followup_run} outcome=resume_retry reason=already_regranted"
					elif [[ "${followup_verdict}" =~ ^(descope|operator_step)$ ]]; then
						if ! unblock_protected_context_merge; then
							unblock_log "item=${ITEM} fixup=${wait_fixup} outcome=skip reason=followup_handoff_failed"
							return 0
						fi
						ops_file="${RUNTIME_DIR}/followup_handoff_ops.json"
						# Pass --done-text only for the success-no-op case, so a merged
						# fix-up keeps the call (and its text) unchanged.
						local -a handoff_done_args=()
						if [ "${fixup_done_text}" != "merged" ]; then
							handoff_done_args=(--done-text "${fixup_done_text}")
						fi
						if ! unblock_py "${SUPPORT_DIR}/scripts/unblock_actions.py" followup-handoff --context-file "${RUNTIME_DIR}/context.json" \
							--fixup "${wait_fixup}" --verdict "${followup_verdict}" ${handoff_done_args[@]+"${handoff_done_args[@]}"} > "${ops_file}" \
							|| ! unblock_run_ops "${ops_file}"; then
							# The wait stays open, so the next run retries; the keyed
							# operator step and the hold marker make that idempotent.
							unblock_log "item=${ITEM} fixup=${wait_fixup} outcome=skip reason=followup_handoff_failed"
							return 0
						fi
						unblock_patch_comment "${wait_id}" "Fix-up #${wait_fixup} ${fixup_done_text}, but the automation-path guard's rejection of run ${followup_run} is still the newest guard result; the unblock judge handed this item to an operator instead of posting a resume command.

<!-- ai:unblock-wait:v1 item=${ITEM} fixup=${wait_fixup} done -->" || true
						unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} outcome=followup_handoff fixup=${wait_fixup} run=${followup_run}"
						return 0
					fi
				fi
				# Q126 (#6831): a fix-up whose operator step waits on a person does
				# not resume the item; it holds it until that step is done.
				local step_placeholder="" operator_step_dark=""
				if unblock_wait_enabled; then
					step_placeholder="$(unblock_operator_step_placeholder "${wait_at}")"
				fi
				# Phase 5a (#10658): a merged `_UNSET_OPERATOR_STEP` fix-up resumes the
				# item with that code off instead of holding or escalating it; the
				# step stays recorded in the operator-step tracker. A fix-up closed as
				# already implemented keeps the hold or escalation below.
				# The resume does not depend on UNBLOCK_JUDGE_WAIT_ENABLED: with waits
				# off the placeholder is looked up here, so the tracker comment is posted too.
				if [ "${fixup_done_text}" = "merged" ]; then
					local operator_step_dark_candidate="${step_placeholder}"
					[ -n "${operator_step_dark_candidate}" ] || operator_step_dark_candidate="$(unblock_operator_step_placeholder "${wait_at}")"
					if [ -n "${operator_step_dark_candidate}" ] && unblock_operator_step_resume_enabled; then
						operator_step_dark="${operator_step_dark_candidate}"
						step_placeholder=""
					fi
				fi
				# Issue #9484: hold only on a step that sets a repository variable or
				# secret named exactly like the placeholder (the one condition the
				# judge can check). Any other step, or a verdict comment without the
				# kind line, is escalated to a person once instead of held forever.
				if [ -n "${step_placeholder}" ]; then
					local step_record step_kind step_instructions step_escalation_reason step_escalation_marker step_escalation_steps
					step_record="$(unblock_operator_step_record "${wait_at}")"
					[ -n "${step_record}" ] || step_record='{}'
					step_kind="$(jq -r --arg n "${step_placeholder}" 'if .name == $n then (.kind // "") else "" end' <<< "${step_record}" 2>/dev/null || true)"
					if [ "${step_kind}" != "variable_or_secret" ]; then
						step_instructions="$(jq -r --arg n "${step_placeholder}" 'if .name == $n then (.instructions // "") else "" end' <<< "${step_record}" 2>/dev/null || true)"
						step_escalation_reason="not_a_variable_step"
						[ -z "${step_kind}" ] && step_escalation_reason="no_step_kind"
						step_escalation_marker="<!-- ai:unblock-wait:v1 item=${ITEM} escalated=operator_step ref=${step_placeholder} -->"
						if [ -n "${step_instructions}" ]; then
							step_escalation_steps="The recorded operator step:

> ${step_instructions}"
						else
							step_escalation_steps="The steps are in this repository's open \`ai:operator-step\` entry \`unblock-${ITEM}\`."
						fi
						# Issue #11515: record the step in this repository's `ai:operator-step`
						# issue on both paths below, with the same key, source and step shape
						# as the verdict-time entry (unblock_actions.py; the ledger collapses
						# operator_instructions to one line, so the recorded line is the whole
						# text), so reruns never duplicate it. The write is skipped when the
						# tracker already holds an entry for the key naming this placeholder (a
						# ticked entry is never reposted as pending; the verdict-time entry of a
						# legacy verdict comment without an "Operator instructions:" line holds
						# the real steps, so generic text never supersedes it). When no such
						# entry exists (for example the verdict-time write failed), a legacy
						# verdict writes generic text naming the placeholder, so the step the
						# comments below claim is listed is really there. A failed write keeps
						# the fix-up wait open (next run retries) and closes nothing.
						# A merged fix-up on an issue item delivered the code, and the verdict's
						# "Stays off behind" line says it stays off until the step is done, so
						# the item is closed as completed (`closed_delivered`). Every other case
						# (success-no-op fix-up, a PR or project item, a failed close) parks the
						# item with `ai:needs-human` (`listed`).
						local step_escalation_outcome="listed" step_escalation_ops step_escalation_had_closed="false" step_escalation_delivered_marker
						if [ "${fixup_done_text}" = "merged" ] && [ "${ITEM_KIND}" = "issue" ]; then
							step_escalation_outcome="closed_delivered"
						fi
						step_escalation_delivered_marker="<!-- ai:unblock-operator-step-delivered:v1 item=${ITEM} fixup=${wait_fixup} ref=${step_placeholder} -->"
						step_escalation_ops="${RUNTIME_DIR}/operator_step_escalation_ops.json"
						local step_escalation_entry_text="${step_instructions}"
						[ -n "${step_escalation_entry_text}" ] || step_escalation_entry_text="Complete operator step \`${step_placeholder}\`; the code delivered for #${ITEM} stays off until it is done."
						if unblock_operator_step_entry_exists "unblock-${ITEM}" "${step_placeholder}"; then
							if [ -z "${step_instructions}" ]; then
								unblock_log "item=${ITEM} fixup=${wait_fixup} op=operator_step key=unblock-${ITEM} outcome=skip reason=no_recorded_instructions"
							else
								unblock_log "item=${ITEM} fixup=${wait_fixup} op=operator_step key=unblock-${ITEM} outcome=skip reason=entry_exists"
							fi
						elif ! jq -n --arg key "unblock-${ITEM}" --arg source "Unblock judge, #${ITEM}" --arg title "Clear the block on #${ITEM}" \
							--arg instructions "${step_escalation_entry_text}" --arg dormant "${step_placeholder}" \
							'{ops: [{op: "operator_step", key: $key, source: $source, steps: [{title: $title, instructions: $instructions, dormant_until: $dormant}]}]}' \
							> "${step_escalation_ops}" 2>/dev/null || ! unblock_run_ops "${step_escalation_ops}"; then
							unblock_log "item=${ITEM} fixup=${wait_fixup} op=escalate escalated=operator_step ref=${step_placeholder} outcome=skip reason=operator_step_record_failed"
							return 0
						fi
						if [ "${step_escalation_outcome}" = "closed_delivered" ]; then
							# `ai:closed` already on the item counts as pre-existing only when no
							# earlier run of this judge posted the delivered marker (that run's
							# own label, left by a failed close, is still ours to remove).
							if jq -e 'index("ai:closed") != null' "${RUNTIME_DIR}/labels.json" >/dev/null 2>&1 \
								&& ! jq -e --arg login "${UNBLOCK_LOGIN}" --arg marker "${step_escalation_delivered_marker}" \
									'any(.[]; (.user.login // "") == $login and ((.body // "") | sub("\\s+$"; "") | endswith($marker)))' \
									"${RUNTIME_DIR}/item_comments.json" >/dev/null 2>&1; then
								step_escalation_had_closed="true"
							fi
							UNBLOCK_NOTHING_TO_IMPLEMENT_RESULT=""
							unblock_nothing_to_implement_write "${wait_fixup}" "Closing as completed: fix-up #${wait_fixup} merged and delivered this item's code. That code stays off behind \`${step_placeholder}\` until the operator step is done. The unblock judge cannot check that step (it is not a repository variable or secret), so it is listed as entry \`unblock-${ITEM}\` in this repository's open \`ai:operator-step\` issue for a person to do. Reopen this issue and reply \`/reclarify\` if work is still missing." \
								"operator_step_delivered" "ref=${step_placeholder}" "${step_escalation_delivered_marker}"
							if [ "${UNBLOCK_NOTHING_TO_IMPLEMENT_RESULT}" = "closed" ]; then
								unblock_patch_comment "${wait_id}" "Fix-up #${wait_fixup} ${fixup_done_text}; the unblock judge closed this item as delivered and listed operator step \`${step_placeholder}\` in this repository's \`ai:operator-step\` issue.

<!-- ai:unblock-wait:v1 item=${ITEM} fixup=${wait_fixup} done -->" || true
								unblock_tg "WARNING" "Unblock judge closed #${ITEM} as delivered by fix-up #${wait_fixup}; operator step ${step_placeholder} is listed in the ai:operator-step issue (${REPOSITORY})."
								unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fixup=${wait_fixup} op=escalate escalated=operator_step ref=${step_placeholder} outcome=closed_delivered reason=${step_escalation_reason}"
								echo "UNBLOCK_OPERATOR_STEP_ESCALATED item=${ITEM} step=${step_placeholder} outcome=closed_delivered"
								return 0
							fi
							# The helper logged which write failed. An open item must never carry
							# the terminal `ai:closed` label, so a label this run added is removed
							# (a 404 means it was never added), then the item is listed. When that
							# removal fails, the item is not parked: orchestrate_lib.py counts an
							# `ai:closed` item as closed even while open. The fix-up wait stays
							# open, so the next run retries the close (its comment is posted once).
							if [ "${step_escalation_had_closed}" != "true" ] \
								&& ! gh api -X DELETE "repos/${REPOSITORY}/issues/${ITEM}/labels/$(jq -rn '"ai:closed" | @uri')" >/dev/null 2> "${RUNTIME_DIR}/operator_step_escalation_unlabel.txt" \
								&& ! grep -q 'HTTP 404' "${RUNTIME_DIR}/operator_step_escalation_unlabel.txt"; then
								unblock_log "item=${ITEM} fixup=${wait_fixup} op=remove_label label=ai:closed outcome=failed"
								unblock_log "item=${ITEM} fixup=${wait_fixup} op=escalate escalated=operator_step ref=${step_placeholder} outcome=skip reason=closed_label_removal_failed"
								return 0
							fi
							unblock_log "item=${ITEM} fixup=${wait_fixup} op=close escalated=operator_step ref=${step_placeholder} outcome=failed fallback=listed"
							step_escalation_outcome="listed"
						fi
						# Posted once per fix-up: an escalation already posted for it (the
						# wait marker update failed afterwards) is not posted again.
						if ! jq -e --arg login "${UNBLOCK_LOGIN}" --arg marker "${step_escalation_marker}" --arg at "${wait_at}" '
							any(.[]; ((.user.login // "") == $login) and ((.created_at // "") >= $at)
								and (((.body // "") | split("\n") | map(select(test("\\S")) | rtrimstr("\r")) | last // "") == $marker))
						' "${RUNTIME_DIR}/item_comments.json" >/dev/null 2>&1; then
							if ! gh api "repos/${REPOSITORY}/issues/${ITEM}/comments" -f body="Fix-up #${wait_fixup} ${fixup_done_text}. Its operator step \`${step_placeholder}\` is not a repository variable or secret the unblock judge can check, so the judge cannot tell when it is done and will not resume this item by itself.

${step_escalation_steps}

Do the step, then post this item's resume command.

${step_escalation_marker}" >/dev/null 2>&1; then
								# The fix-up wait stays open, so the next run tries again.
								unblock_log "item=${ITEM} fixup=${wait_fixup} op=escalate escalated=operator_step ref=${step_placeholder} outcome=skip reason=escalation_record_failed"
								return 0
							fi
						fi
						# Issue #11515: park the item (`ai:needs-human` plus the needs-human
						# digest entry, one page) so the parked sweep shows it. A failed park
						# keeps the fix-up wait open; park and upsert are both idempotent.
						step_escalation_ops="${RUNTIME_DIR}/operator_step_escalation_park_ops.json"
						if ! jq -n --argjson issue "${ITEM}" --arg kind "${ITEM_KIND}" --arg stop "${ITEM_STOP}" \
							'{ops: [{op: "needs_human", issue: $issue, kind: $kind, stop: $stop, reason: "operator_step_escalated"}]}' \
							> "${step_escalation_ops}" 2>/dev/null || ! unblock_run_ops "${step_escalation_ops}"; then
							unblock_log "item=${ITEM} fixup=${wait_fixup} op=escalate escalated=operator_step ref=${step_placeholder} outcome=skip reason=needs_human_park_failed"
							return 0
						fi
						unblock_patch_comment "${wait_id}" "Fix-up #${wait_fixup} ${fixup_done_text}; the unblock judge escalated operator step \`${step_placeholder}\` to a person instead of holding this item.

<!-- ai:unblock-wait:v1 item=${ITEM} fixup=${wait_fixup} done -->" || true
						unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fixup=${wait_fixup} op=escalate escalated=operator_step ref=${step_placeholder} outcome=escalated reason=${step_escalation_reason}"
						echo "UNBLOCK_OPERATOR_STEP_ESCALATED item=${ITEM} step=${step_placeholder} outcome=listed"
						return 0
					fi
				fi
				# A hold already posted for this fix-up (its wait marker update failed
				# afterwards) is not posted again: holds count toward MAX_HOLDS_PER_ITEM.
				local prior_hold prior_hold_kind prior_hold_ref prior_hold_at
				prior_hold=""
				[ -n "${step_placeholder}" ] && prior_hold="$(unblock_latest_hold)"
				if [ -n "${prior_hold}" ]; then
					read -r _ prior_hold_kind prior_hold_ref _ prior_hold_at _ <<< "${prior_hold}"
					if [ "${prior_hold_kind}" != "placeholder_retired" ] || [ "${prior_hold_ref}" != "${step_placeholder}" ] \
						|| [[ "${prior_hold_at}" < "${wait_at}" ]]; then
						prior_hold=""
					fi
				fi
				if [ -n "${step_placeholder}" ]; then
					if [ -z "${prior_hold}" ] && ! gh api "repos/${REPOSITORY}/issues/${ITEM}/comments" -f body="Fix-up #${wait_fixup} ${fixup_done_text}. Its operator step \`${step_placeholder}\` still needs a person, so the unblock judge holds this item until that step is done instead of resuming it now. $(unblock_hold_resume_hint placeholder_retired "${step_placeholder}") This hold uses no round.

<!-- ai:unblock-wait:v1 item=${ITEM} hold=placeholder_retired ref=${step_placeholder} -->" >/dev/null 2>&1; then
						# The fix-up wait stays open, so the next run tries again.
						unblock_log "item=${ITEM} fixup=${wait_fixup} op=hold hold=placeholder_retired ref=${step_placeholder} outcome=skip reason=hold_record_failed"
						return 0
					fi
					unblock_patch_comment "${wait_id}" "Fix-up #${wait_fixup} ${fixup_done_text}; the unblock judge holds this item until operator step \`${step_placeholder}\` is done.

<!-- ai:unblock-wait:v1 item=${ITEM} fixup=${wait_fixup} done -->" || true
					unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fixup=${wait_fixup} op=hold hold=placeholder_retired ref=${step_placeholder} outcome=held"
					return 0
				fi
				# #8470: nothing-to-implement stops are closed, not resumed into the same block.
				if unblock_nothing_to_implement_close "${wait_fixup}" "${fixup_done_text}" "${tracking}"; then
					if [ "${UNBLOCK_NOTHING_TO_IMPLEMENT_RESULT:-}" = "closed" ]; then
						unblock_patch_comment "${wait_id}" "Fix-up #${wait_fixup} ${fixup_done_text}; planning had found nothing to implement here, so the unblock judge closed this item as completed instead of posting a resume command.

<!-- ai:unblock-wait:v1 item=${ITEM} fixup=${wait_fixup} done -->" || true
					fi
					return 0
				fi
				# #8530: a heal issue whose fix-up already delivered its fix on the
				# default branch is closed, not re-planned on its target branch.
				if unblock_fixup_delivered_close "${wait_fixup}" "${fixup_done_text}" "${tracking}"; then
					if [ "${UNBLOCK_FIXUP_DELIVERED_RESULT:-}" = "closed" ]; then
						unblock_patch_comment "${wait_id}" "Fix-up #${wait_fixup} merged; it already carried this item's fix, so the unblock judge closed this item as completed instead of posting a resume command.

<!-- ai:unblock-wait:v1 item=${ITEM} fixup=${wait_fixup} done -->" \
							|| unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fixup=${wait_fixup} op=fixup_delivered outcome=warn reason=wait_update_failed"
					fi
					return 0
				fi
				ops_file="${RUNTIME_DIR}/followup_ops.json"
				# The resume note names how the wait ended; a merged fix-up keeps the old call.
				local -a followup_done_args=()
				if [ "${fixup_done_text}" != "merged" ]; then
					followup_done_args=(--done-text "${fixup_done_text}")
				fi
				if [ -n "${operator_step_dark}" ]; then
					followup_done_args+=(--operator-step "${operator_step_dark}")
				fi
				if ! unblock_py "${SUPPORT_DIR}/scripts/unblock_actions.py" followup --context-file "${RUNTIME_DIR}/context.json" --fixup "${wait_fixup}" ${followup_done_args[@]+"${followup_done_args[@]}"} > "${ops_file}" \
					|| ! unblock_operator_step_dark_dedup "${ops_file}" "${operator_step_dark}" "${wait_at}" \
					|| ! unblock_run_ops "${ops_file}"; then
					unblock_log "item=${ITEM} fixup=${wait_fixup} outcome=skip reason=followup_failed"
					return 0
				fi
				if [ -n "${operator_step_dark}" ]; then
					unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fixup=${wait_fixup} op=operator_step outcome=resumed_dark placeholder=${operator_step_dark}"
					unblock_patch_comment "${wait_id}" "Fix-up #${wait_fixup} merged; operator step \`${operator_step_dark}\` is recorded in the operator-step tracker and this item continues with that code off; the unblock judge posted this item's resume command.

<!-- ai:unblock-wait:v1 item=${ITEM} fixup=${wait_fixup} done -->" || true
				else
					unblock_patch_comment "${wait_id}" "Fix-up #${wait_fixup} ${fixup_done_text}; the unblock judge posted this item's resume command.

<!-- ai:unblock-wait:v1 item=${ITEM} fixup=${wait_fixup} done -->" || true
				fi
				unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fixup=${wait_fixup} outcome=followup"
				return 0
			fi
			if [ "$(jq -r '.state // ""' <<< "${fixup_json}")" = "open" ] \
				&& [ "$(unblock_hours_since "${wait_at}")" -lt "${UNBLOCK_JUDGE_FIXUP_WAIT_HOURS:-72}" ]; then
				unblock_patch_comment "${wait_id}" "Waiting for fix-up #${wait_fixup} to merge; the unblock judge resumes this item afterwards. Last checked ${now}.

<!-- ai:unblock-wait:v1 item=${ITEM} fixup=${wait_fixup} -->" || true
				unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fixup=${wait_fixup} outcome=waiting"
				return 0
			fi
			# Closed without merging, or waited too long: judge again.
			unblock_patch_comment "${wait_id}" "Fix-up #${wait_fixup} did not merge in time; the unblock judge decides again.

<!-- ai:unblock-wait:v1 item=${ITEM} fixup=${wait_fixup} done -->" || true
			last_activity="${now}"
		fi
	fi

	# Q129: a resolved check-triage issue is closed with evidence, no round used.
	if [ "${ITEM_KIND}" = "issue" ] && [ -f "${SUPPORT_DIR}/scripts/check_triage_resolution.py" ] \
		&& jq -e 'index("ai:check-triage") != null' "${RUNTIME_DIR}/labels.json" >/dev/null 2>&1 \
		&& unblock_check_triage_resolved; then
		return 0
	fi

	# Phase 8b (#10062): a nothing-to-implement block whose plan run verified
	# the listed tests (trusted success-no-op marker) but could not close the
	# issue is closed without a fix-up; a pending fix-up above still comes first.
	# An ai:check-triage issue is skipped: planning-ref tests are not evidence
	# that its failing check passes, so it stays with Q129 above and the #9659
	# note below (plan.yml promises those issues close with check evidence).
	if [ "${ITEM_KIND}" = "issue" ] && [ -z "${tracking}" ] \
		&& ! jq -e 'index("ai:check-triage") != null' "${RUNTIME_DIR}/labels.json" >/dev/null 2>&1 \
		&& unblock_nothing_to_implement_close "" "" "${tracking}" "verified"; then
		return 0
	fi

	# #9659: a check-triage issue planning found nothing to implement for waits
	# on its check (noted once) instead of looping planning with a resume.
	if [ "${ITEM_KIND}" = "issue" ] && [ -z "${tracking}" ] && unblock_triage_superseded_note "${tracking}"; then
		return 0
	fi

	# #9808: an orchestrator sub-issue planning found nothing to implement for
	# is closed as completed (its work is on the integration branch), no round
	# and no model call, instead of looping planning with a resume.
	if [ "${ITEM_KIND}" = "issue" ] && [ -n "${tracking}" ] && unblock_nothing_to_implement_orchestrator_close "" "" "${tracking}"; then
		return 0
	fi

	# Q148: a heal issue whose failure a sibling already fixed is closed, no round used.
	if [ "${ITEM_KIND}" = "issue" ] && [ -z "${tracking}" ] \
		&& jq -e 'index("ai:workflow-heal") != null' "${RUNTIME_DIR}/labels.json" >/dev/null 2>&1 \
		&& unblock_heal_already_fixed; then
		return 0
	fi

	# A hold from a `wait` verdict or an operator step (Q116, Q126): no round
	# and no resume until its condition holds; then the stop's resume command.
	local hold hold_id hold_kind hold_ref hold_state hold_at hold_updated hold_status hold_desc hold_reason hold_met_suffix
	# Phase 5a (#10658): set when a placeholder_retired hold ends because its fix-up merged.
	local hold_resumed_dark=""
	local -a hold_followup_args=()
	# #10881: the hold marker's ` delivers=true` token, kept on every rewrite.
	local hold_delivers="false" hold_delivers_token="" hold_post_json="" hold_new_id=""
	# #10383: set only when this item's hold waits on an escalated fix-up.
	local unblock_host_terminal="" unblock_host_terminal_hold_id="" unblock_host_terminal_ref=""
	hold=""
	[ "${untrusted_project_pr}" = "true" ] || hold="$(unblock_latest_hold)"
	if [ -n "${hold}" ]; then
		read -r hold_id hold_kind hold_ref hold_state hold_at hold_updated hold_delivers <<< "${hold}"
		if [ "${hold_delivers}" = "true" ] && [ "${hold_kind}" = "pr_on_branch" ]; then
			hold_delivers_token=" delivers=true"
		else
			hold_delivers="false"
		fi
		if [ "${hold_state}" != "open" ]; then
			# Like a fix-up's follow-up, the end of a hold restarts the 24-hour clock.
			if [ -z "${last_activity}" ] || [[ "${hold_updated}" > "${last_activity}" ]]; then
				last_activity="${hold_updated}"
			fi
		else
			hold_desc="$(unblock_hold_description "${hold_kind}" "${hold_ref}")"
			if unblock_hold_resumed_since "${hold_at}"; then
				hold_status="resumed"
			elif unblock_wait_enabled; then
				# #9967 handoff files; RUNTIME_DIR may hold a previous run's.
				rm -f "${RUNTIME_DIR}/hold_met_reason" "${RUNTIME_DIR}/hold_recurrence.json" "${RUNTIME_DIR}/hold_pr_facts.json" \
					"${RUNTIME_DIR}/hold_workflow_run_branch_unseen"
				hold_status="$(unblock_hold_condition "${hold_kind}" "${hold_ref}" "${hold_at}")"
			else
				hold_status="disabled"
			fi
			# Issue #11512: an unmet workflow_run hold whose window shows no run of
			# this repository on its branch may name a branch the workflow never
			# runs on (11117 waited 4+ days on test-and-mark-stable.yml@main). When
			# the workflow did not run there lately: one other branch in its recent runs
			# moves the hold there (same comment, so created_at stays the bound)
			# and checks it again now; several branches end it (cannot_be_met),
			# so the judge decides again. Anything unclear keeps the hold.
			# hold_wb_note carries the reason into every later patch of this
			# hold in this run, so the final comment still says why.
			local hold_wb_note=""
			if [ "${hold_kind}" = "workflow_run" ] && [ "${hold_status}" = "unmet" ] \
				&& [ -f "${RUNTIME_DIR}/hold_workflow_run_branch_unseen" ]; then
				local hold_wb_json hold_wb_decision hold_wb_file hold_wb_branch hold_wb_to="" hold_wb_line="" hold_wb_count
				hold_wb_file="${hold_ref%%@*}"
				hold_wb_branch="${hold_ref#*@}"
				hold_wb_json="$(unblock_workflow_run_branch_check "${hold_wb_file}" "${hold_wb_branch}")"
				hold_wb_decision="$(jq -r '.decision // "keep"' <<< "${hold_wb_json}" 2>/dev/null || true)"
				case "${hold_wb_decision}" in
					correct)
						hold_wb_to="$(jq -r '.to // ""' <<< "${hold_wb_json}" 2>/dev/null || true)"
						if [ -n "${hold_wb_to}" ]; then
							# hold-marker validates the corrected ref as any workflow_run ref.
							hold_wb_line="$(unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" hold-marker --item "${ITEM}" --kind workflow_run \
								--ref "${hold_wb_file}@${hold_wb_to}" 2>/dev/null | jq -r '.marker // empty' 2>/dev/null || true)"
						fi
						hold_wb_note="Workflow \`${hold_wb_file}\` has not run on \`${hold_wb_branch}\` in the last $(( $(unblock_wait_max_hours) / 24 )) days and its recent runs are all on \`${hold_wb_to}\`, so the unblock judge moved this hold to that branch."
						if [ -n "${hold_wb_line}" ] && unblock_patch_comment "${hold_id}" "Waiting for $(unblock_hold_description workflow_run "${hold_wb_file}@${hold_wb_to}"). ${hold_wb_note} This hold uses no round. Last checked ${now}.

${hold_wb_line}"; then
							echo "UNBLOCK_HOLD_BRANCH_CORRECTED item=${ITEM} file=${hold_wb_file} from=${hold_wb_branch} to=${hold_wb_to}"
							hold_ref="${hold_wb_file}@${hold_wb_to}"
							hold_desc="$(unblock_hold_description "${hold_kind}" "${hold_ref}")"
							rm -f "${RUNTIME_DIR}/hold_met_reason" "${RUNTIME_DIR}/hold_recurrence.json" "${RUNTIME_DIR}/hold_pr_facts.json" \
								"${RUNTIME_DIR}/hold_workflow_run_branch_unseen"
							hold_status="$(unblock_hold_condition "${hold_kind}" "${hold_ref}" "${hold_at}")"
						else
							# The hold stays on its old branch; the next run tries again.
							hold_wb_note=""
							unblock_log "item=${ITEM} op=hold hold=${hold_kind} ref=${hold_ref} outcome=skip reason=hold_refresh_failed"
						fi
						;;
					reject)
						hold_wb_count="$(jq -r '.observed_count // 0' <<< "${hold_wb_json}" 2>/dev/null | tr -cd '0-9' | cut -c1-6)"
						echo "UNBLOCK_HOLD_BRANCH_REJECTED item=${ITEM} file=${hold_wb_file} branch=${hold_wb_branch} observed=${hold_wb_count:-0}"
						# Named in the expiry comment so the judge does not pick it again.
						hold_wb_note="$(unblock_workflow_run_branch_reject_note "${hold_wb_json}" "${hold_wb_file}" "${hold_wb_branch}")"
						# The impossible arm below ends the hold (cannot_be_met).
						hold_status="impossible"
						;;
				esac
			fi
			# Issue #11273: a lifetime-capped project (trusted state) is decided by
			# the integration-cap route. An open placeholder_retired hold from an
			# earlier model verdict waits on a variable that resolves nothing, so it
			# ends now; a met pr_mergeable hold is closed and the item decided again,
			# so the resume comes from a retry_budget round whose new round marker
			# lets the poller reset the lifetime counter (a hold has no round).
			if [ "${project_failed_substituted}" = "true" ] && unblock_integration_cap_state_matches; then
				if [ "${hold_kind}" = "placeholder_retired" ] && { [ "${hold_status}" = "unmet" ] || [ "${hold_status}" = "unknown" ]; }; then
					hold_status="integration_cap"
				elif [ "${hold_kind}" = "pr_mergeable" ] && [ "${hold_status}" = "met" ]; then
					hold_status="met_decide_again"
				fi
			fi
			case "${hold_status}" in
				met_decide_again)
					# Issue #11513: a hold the re-arm dispatched for logs the resolve
					# (after the done PATCH, so a failed PATCH never logs it twice);
					# its marker line is kept above the hold marker. attempts=99 is
					# the head the resolver failed on, spent without a re-arm
					# dispatch (INTEGRATION_REARM_SPENT), so it is not a re-arm resolve.
					local rearm_met_marker="" rearm_met_sha="" rearm_met_attempts="" rearm_met_log="false"
					rearm_met_marker="$(unblock_integration_rearm_previous_marker "${hold_id}")"
					if [[ "${rearm_met_marker}" =~ main_sha=([0-9a-f]{40})\ attempts=([0-9]{1,2}) ]]; then
						rearm_met_sha="${BASH_REMATCH[1]}"
						rearm_met_attempts="$((10#${BASH_REMATCH[2]}))"
						if [ "${rearm_met_attempts}" -gt 0 ] && [ "${rearm_met_attempts}" -ne 99 ]; then
							rearm_met_log="true"
						fi
					fi
					if ! unblock_patch_comment "${hold_id}" "Waited for ${hold_desc}; the unblock judge decides this item again, so its resume opens a new round.${rearm_met_marker:+

${rearm_met_marker}}

<!-- ai:unblock-wait:v1 item=${ITEM} hold=${hold_kind} ref=${hold_ref} done -->"; then
						# The hold must be closed before a retry_budget round is
						# recorded: an open met hold would be decided again next run
						# with retry_budget used, parking a project just resumed.
						unblock_log "item=${ITEM} op=hold hold=${hold_kind} ref=${hold_ref} outcome=skip reason=hold_refresh_failed"
						return 0
					fi
					[ "${rearm_met_log}" != "true" ] || unblock_integration_rearm_log "${hold_ref}" "${rearm_met_sha}" resolved hold_met
					unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=hold hold=${hold_kind} ref=${hold_ref} outcome=met reason=decide_again"
					last_activity="${now}"
					;;
				integration_cap) hold_reason="integration_cap" ;;
				met)
					# #10881: a pull request that delivers a standalone issue closes it.
					if unblock_hold_delivered_close "${hold_id}" "${hold_ref}" "${hold_delivers}" "${tracking}"; then
						return 0
					fi
					# #10881: with the switch off no delivered close was tried, so the
					# done marker drops ` delivers=true` and does not use up the one
					# delivers attempt (holds_met_delivers) once the switch is back on.
					local hold_done_token="${hold_delivers_token}"
					unblock_hold_delivered_close_enabled || hold_done_token=""
					ops_file="${RUNTIME_DIR}/hold_followup_ops.json"
					if [ "${hold_kind}" = "placeholder_retired" ] \
						&& [ "$(head -1 "${RUNTIME_DIR}/hold_met_reason" 2>/dev/null || true)" = "resumed_dark" ]; then
						hold_resumed_dark="true"
						hold_followup_args=(--resumed-dark)
					fi
					if ! unblock_py "${SUPPORT_DIR}/scripts/unblock_actions.py" hold-followup --context-file "${RUNTIME_DIR}/context.json" \
						--kind "${hold_kind}" --ref "${hold_ref}" ${hold_followup_args[@]+"${hold_followup_args[@]}"} > "${ops_file}" \
						|| { [ -n "${hold_resumed_dark}" ] && ! unblock_operator_step_dark_dedup "${ops_file}" "${hold_ref}" "${hold_at}"; } \
						|| ! unblock_run_ops "${ops_file}"; then
						# The hold stays open, so the next run retries the resume.
						unblock_log "item=${ITEM} op=hold hold=${hold_kind} ref=${hold_ref} outcome=skip reason=followup_failed"
						return 0
					fi
					if [ -n "${hold_resumed_dark}" ]; then
						unblock_patch_comment "${hold_id}" "Fix-up merged; operator step \`${hold_ref}\` is recorded in the operator-step tracker and this item continues with that code off; the unblock judge posted this item's resume command.

<!-- ai:unblock-wait:v1 item=${ITEM} hold=${hold_kind} ref=${hold_ref} done -->" \
							|| unblock_log "item=${ITEM} op=hold hold=${hold_kind} ref=${hold_ref} outcome=skip reason=hold_refresh_failed"
						unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=hold hold=${hold_kind} ref=${hold_ref} outcome=resumed_dark"
						return 0
					fi
					unblock_patch_comment "${hold_id}" "Waited for ${hold_desc}; the unblock judge posted this item's resume command.${hold_wb_note:+ ${hold_wb_note}}

<!-- ai:unblock-wait:v1 item=${ITEM} hold=${hold_kind} ref=${hold_ref}${hold_done_token} done -->" \
						|| unblock_log "item=${ITEM} op=hold hold=${hold_kind} ref=${hold_ref} outcome=skip reason=hold_refresh_failed"
					hold_met_suffix=""
					if [ -s "${RUNTIME_DIR}/hold_met_reason" ]; then
						hold_met_suffix=" reason=$(head -1 "${RUNTIME_DIR}/hold_met_reason" | tr -cd 'a-z_' | cut -c1-40)"
					fi
					unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=hold hold=${hold_kind} ref=${hold_ref} outcome=met${hold_met_suffix}"
					return 0
					;;
				unknown)
					# A condition that stays unreadable still ends at the hold's lifetime.
					if [ "$(unblock_hours_since "${hold_at}")" -lt "$(unblock_wait_max_hours)" ]; then
						# Refresh the open hold so the scan (keyed on the marker's
						# updatedAt) waits UNBLOCK_JUDGE_RETRY_HOURS before re-dispatching.
						# Issue #11273: a pr_mergeable hold keeps naming the files and the merge.
						local hold_cap_unknown_text="" rearm_unknown_marker=""
						[ "${hold_kind}" = "pr_mergeable" ] && hold_cap_unknown_text="$(unblock_integration_cap_hold_text)"
						# Issue #11513: keep the re-arm budget line across the refresh.
						[ "${hold_kind}" = "pr_mergeable" ] && rearm_unknown_marker="$(unblock_integration_rearm_previous_marker "${hold_id}")"
						unblock_patch_comment "${hold_id}" "Waiting for ${hold_desc}; the condition could not be read this time, so the unblock judge checks again later.${hold_cap_unknown_text:+ ${hold_cap_unknown_text}}${hold_wb_note:+ ${hold_wb_note}} This hold uses no round. Last checked ${now}.${rearm_unknown_marker:+

${rearm_unknown_marker}}

<!-- ai:unblock-wait:v1 item=${ITEM} hold=${hold_kind} ref=${hold_ref}${hold_delivers_token} -->" \
							|| unblock_log "item=${ITEM} op=hold hold=${hold_kind} ref=${hold_ref} outcome=skip reason=hold_refresh_failed"
						unblock_log "item=${ITEM} op=hold hold=${hold_kind} ref=${hold_ref} outcome=skip reason=hold_check_unavailable"
						return 0
					fi
					hold_reason="max_days"
					;;
				unmet)
					# Issue #11787: a hold on the item's own approved, green PR waits on
					# itself; hand the item back to the merge path (never a merge here).
					if [ "${hold_kind}" = "pr_on_branch" ] && [ "${ITEM_KIND}" = "issue" ] \
						&& [ -s "${RUNTIME_DIR}/hold_pr_facts.json" ]; then
						local handback_file="${RUNTIME_DIR}/own_pr_hold_handback.json" handback_pr=""
						if MERGE_LEASE_WAIT_LABEL="${UNBLOCK_OWN_PR_WAIT_LABEL:-${MERGE_LEASE_WAIT_LABEL:-}}" unblock_py "${SUPPORT_DIR}/scripts/unblock_actions.py" own-pr-hold-handback --context-file "${RUNTIME_DIR}/context.json" \
							--kind "${hold_kind}" --ref "${hold_ref}" --pr-facts-file "${RUNTIME_DIR}/hold_pr_facts.json" > "${handback_file}" 2>/dev/null \
							&& [ "$(jq -r '.decision // ""' "${handback_file}" 2>/dev/null)" = "handback" ]; then
							handback_pr="$(jq -r '.pr // "" | tostring' "${handback_file}" 2>/dev/null | tr -cd '0-9')"
							if unblock_run_ops "${handback_file}"; then
								unblock_patch_comment "${hold_id}" "Stopped waiting for ${hold_desc}: it is this item's own pull request, and it is approved and green, so the unblock judge handed the item back to the merge path. The unblock judge never merges the pull request itself.

<!-- ai:unblock-wait:v1 item=${ITEM} hold=${hold_kind} ref=${hold_ref}${hold_delivers_token} expired -->" \
									|| unblock_log "item=${ITEM} op=hold hold=${hold_kind} ref=${hold_ref} outcome=warn reason=hold_refresh_failed"
								unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=hold hold=${hold_kind} ref=${hold_ref} outcome=handed_back reason=own_pr_green pr=${handback_pr:-unknown}"
								return 0
							fi
							unblock_log "item=${ITEM} op=hold hold=${hold_kind} ref=${hold_ref} outcome=skip reason=label_failed"
						fi
					fi
					if [ "$(unblock_hours_since "${hold_at}")" -lt "$(unblock_wait_max_hours)" ]; then
						# Issue #11273: a pr_mergeable hold keeps naming the conflicting files and the merge.
						local hold_cap_text="" rearm_applies="false" rearm_claimed="false"
						[ "${hold_kind}" = "pr_mergeable" ] && hold_cap_text="$(unblock_integration_cap_hold_text)"
						# Issue #11513: re-arm the integration conflict resolver for a
						# lifetime-capped project. The decision's marker goes into this
						# refresh (the claim); the dispatch follows only a successful one.
						UNBLOCK_REARM_MARKER=""
						if [ "${hold_kind}" = "pr_mergeable" ] && [ "${ITEM_KIND}" = "project" ] \
							&& [ "${project_failed_substituted}" = "true" ] && unblock_integration_cap_state_matches; then
							rearm_applies="true"
							unblock_integration_rearm_decide "${hold_id}"
						elif [ "${hold_kind}" = "pr_mergeable" ]; then
							UNBLOCK_REARM_MARKER="$(unblock_integration_rearm_previous_marker "${hold_id}")"
						fi
						if unblock_patch_comment "${hold_id}" "Waiting for ${hold_desc}. $(unblock_hold_resume_hint "${hold_kind}" "${hold_ref}" "${hold_cap_text}")${hold_wb_note:+ ${hold_wb_note}} This hold uses no round. Last checked ${now}.${UNBLOCK_REARM_MARKER:+

${UNBLOCK_REARM_MARKER}}

<!-- ai:unblock-wait:v1 item=${ITEM} hold=${hold_kind} ref=${hold_ref}${hold_delivers_token} -->"; then
							rearm_claimed="true"
						else
							unblock_log "item=${ITEM} op=hold hold=${hold_kind} ref=${hold_ref} outcome=skip reason=hold_refresh_failed"
						fi
						[ "${rearm_applies}" = "true" ] && unblock_integration_rearm_act "${hold_ref}" "${rearm_claimed}"
						unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=hold hold=${hold_kind} ref=${hold_ref} outcome=holding"
						return 0
					fi
					hold_reason="max_days"
					;;
				impossible)
					if [ "${hold_kind}" = "placeholder_retired" ] \
						&& [ "$(jq -r '.decision // ""' "${RUNTIME_DIR}/hold_recurrence.json" 2>/dev/null)" = "close" ]; then
						unblock_hold_close_no_recurrence "${hold_id}" "${hold_kind}" "${hold_ref}"
						return 0
					fi
					hold_reason="cannot_be_met"
					;;
				escalated)
					# #10383: the fix-up is blocked and escalated, so it never closes
					# on its own. The ledger's host-forced terminal close parks this
					# item below; the hold is ended only once that has acted, so an
					# earlier exit leaves it open for the next run.
					unblock_host_terminal="fixup_escalated"
					unblock_host_terminal_hold_id="${hold_id}"
					unblock_host_terminal_ref="${hold_ref}"
					unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=hold hold=${hold_kind} ref=${hold_ref} outcome=fixup_escalated"
					;;
				resumed) hold_reason="resumed" ;;
				*) hold_reason="waits_disabled" ;;
			esac
			if [ "${hold_status}" != "escalated" ] && [ "${hold_status}" != "met_decide_again" ]; then
				unblock_patch_comment "${hold_id}" "Stopped waiting for ${hold_desc} (${hold_reason}); the unblock judge decides again.${hold_wb_note:+ ${hold_wb_note}}

<!-- ai:unblock-wait:v1 item=${ITEM} hold=${hold_kind} ref=${hold_ref}${hold_delivers_token} expired -->" \
					|| unblock_log "item=${ITEM} op=hold hold=${hold_kind} ref=${hold_ref} outcome=skip reason=hold_refresh_failed"
				unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=hold hold=${hold_kind} ref=${hold_ref} outcome=expired reason=${hold_reason}"
				last_activity="${now}"
			fi
		fi
	fi

	# Issue #9484: an operator step escalated to a person parks the item until a
	# trusted slash command (the item's resume command) follows the escalation.
	# The comment is refreshed so the scan does not re-dispatch every tick.
	local escalation="" escalation_id escalation_ref escalation_at
	[ "${untrusted_project_pr}" = "true" ] || escalation="$(unblock_latest_operator_escalation)"
	if [ -n "${escalation}" ]; then
		read -r escalation_id escalation_ref escalation_at <<< "${escalation}"
		if ! unblock_hold_resumed_since "${escalation_at}"; then
			if [[ "${escalation_id}" =~ ^[0-9]+$ ]]; then
				jq -r --argjson id "${escalation_id}" '[.[] | select(.id == $id) | (.body // "")] | first // ""' \
					"${RUNTIME_DIR}/item_comments.json" 2>/dev/null \
					| grep -v -e '^<!-- ai:unblock-wait:v1 ' -e '^Still waiting for an operator; last checked ' \
					> "${RUNTIME_DIR}/escalation_body.txt" || true
				# Trailing blank lines are dropped so repeated refreshes do not grow the body.
				unblock_patch_comment "${escalation_id}" "$(cat "${RUNTIME_DIR}/escalation_body.txt")
Still waiting for an operator; last checked ${now}.

<!-- ai:unblock-wait:v1 item=${ITEM} escalated=operator_step ref=${escalation_ref} -->" \
					|| unblock_log "item=${ITEM} op=escalation_refresh outcome=failed"
			fi
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=escalate ref=${escalation_ref} outcome=skip reason=operator_escalated"
			return 0
		fi
	fi

	# Deterministic exits before the judge: a latch the current guard would not
	# set (Q54), then a blocked fix-up, which never gets a fix-up of its own (Q56).
	if [ "${ITEM_KIND}" = "issue" ]; then
		if [ "${ITEM_STOP}" = "scope-blocked" ] && unblock_try_regrant; then
			return 0
		fi
		local fixup_origin
		fixup_origin="$(unblock_fixup_origin)"
		if [[ "${fixup_origin}" =~ ^[1-9][0-9]*$ ]]; then
			unblock_escalate_fixup "${fixup_origin}"
			return 0
		fi
	fi

	# #9946: a standalone issue blocked with "nothing to implement" after its
	# fix-up wait ended, or with no wait at all (#9215), is closed as completed
	# instead of judged into a resume or escalation. Check-triage issues keep the
	# #9659 gate, and orchestrator-managed issues (even without a parseable
	# tracking line) behave as before; the label check fails closed. The close
	# helper returns 0 after a close or a failed write (the next scan retries;
	# its marker is posted once only) and 1 to judge as usual.
	# A done wait counts only when the newest trusted "Planning blocked" comment
	# came after it ended: a wait marked done because its fix-up "did not merge
	# in time" must not let an older block close the issue.
	if [ "${ITEM_KIND}" = "issue" ] && [ -z "${tracking}" ] \
		&& { [ -z "${wait}" ] || { [ "${wait_state:-}" = "done" ] \
			&& jq -e --arg login "${UNBLOCK_LOGIN}" --arg after "${wait_updated:-${wait_at:-}}" '[.[] | select((.user.login // "") == $login)
				| select(((.body // "") | split("\n") | map(rtrimstr("\r")) | map(select(test("\\S"))) | first // "") == "Planning blocked: human input required.")
				| (.created_at // "")] | (max // "") > $after' "${RUNTIME_DIR}/item_comments.json" >/dev/null 2>&1; }; } \
		&& jq -e 'index("ai:check-triage") == null and index("ai:orchestrator-managed") == null' "${RUNTIME_DIR}/labels.json" >/dev/null 2>&1 \
		&& unblock_nothing_to_implement_close "" "" "${tracking}"; then
		return 0
	fi

	# Evidence and fingerprint.
	echo '[]' > "${RUNTIME_DIR}/failing_checks.json"
	if [ "${ITEM_KIND}" = "pr" ]; then
		if [[ "${head_sha}" =~ ^[0-9a-f]{40}$ ]]; then
			gh api "repos/${REPOSITORY}/commits/${head_sha}/check-runs?per_page=100" \
				--jq '[.check_runs[] | select(.conclusion == "failure" or .conclusion == "timed_out") | .name]' \
				> "${RUNTIME_DIR}/failing_checks.json" 2>/dev/null || echo '[]' > "${RUNTIME_DIR}/failing_checks.json"
		fi
	fi
	unblock_linked_open_pr
	# Issue #11754: an issue a `base_delivered` verdict parked stays with a
	# person while its linked PR is still on the judged head; the scan's
	# parked skip needs a `close` verdict, so hold it here.
	if unblock_base_delivered_held; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=base_delivered outcome=held reason=parked_for_person"
		return 0
	fi
	# Issue #11754: offer base_delivered only after a merge-conflict hand-over
	# on the linked PR's current head and with base-commit evidence.
	UNBLOCK_BASE_DELIVERED_READY="false"
	rm -f "${RUNTIME_DIR}/base_commits.json" 2>/dev/null || true
	if unblock_base_delivered_gate; then
		if unblock_base_commits; then
			UNBLOCK_BASE_DELIVERED_READY="true"
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=base_delivered outcome=offered reason=handover"
		else
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=base_delivered outcome=not_offered reason=base_commits_unavailable"
		fi
	fi
	unblock_evidence > "${RUNTIME_DIR}/evidence.json" 2>/dev/null || echo '{"reason": "unreadable"}' > "${RUNTIME_DIR}/evidence.json"
	fp="$(unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" fingerprint --stop "${ITEM_STOP}" --evidence-file "${RUNTIME_DIR}/evidence.json" | jq -r '.fingerprint // empty')"
	if ! [[ "${fp}" =~ ^[0-9a-f]{12}$ ]]; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} outcome=skip reason=fingerprint_failed"
		return 0
	fi
	if ! unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" rejection --item "${ITEM}" --stop "${ITEM_STOP}" \
		--comments-file "${RUNTIME_DIR}/item_comments.json" --trusted-login "${UNBLOCK_LOGIN}" > "${RUNTIME_DIR}/rejection.json"; then
		echo '{"status":"none","reason":"unreadable"}' > "${RUNTIME_DIR}/rejection.json"
	fi
	# Protected-path handoff (#7060), off by default. Reads only the comments
	# already fetched; it never changes the guard or override eligibility.
	# The automation-path guard always latches ai:scope-blocked, so only that
	# stop is held: an old rejection cannot hold a later, unrelated block.
	if unblock_protected_handoff_applies; then
		local protected_file="${RUNTIME_DIR}/protected_rejection.json"
		unblock_protected_rejection_load
		if jq -e '.status == "ok" and .handoff_pending == true' "${protected_file}" >/dev/null 2>&1; then
			# Refresh the hold comment, as the fix-up wait does, so the poller's
			# scan (UNBLOCK_JUDGE_RETRY_HOURS on the marker's updatedAt) does
			# not re-dispatch a judge run that would only skip again.
			local handoff_id handoff_run
			handoff_id="$(jq -r '.handoff_comment_id // empty' "${protected_file}")"
			handoff_run="$(jq -r '.run' "${protected_file}")"
			if [[ "${handoff_id}" =~ ^[0-9]+$ ]] && [[ "${handoff_run}" =~ ^[0-9]+$ ]]; then
				jq -r --argjson id "${handoff_id}" '[.[] | select(.id == $id) | (.body // "")] | first // ""' \
					"${RUNTIME_DIR}/item_comments.json" 2>/dev/null \
					| grep -v -e '^<!-- ai:unblock-wait:v1 ' -e '^Still waiting for an operator; last checked ' \
					> "${RUNTIME_DIR}/handoff_body.txt" || true
				# Trailing blank lines are dropped so repeated refreshes do not grow the body.
				unblock_patch_comment "${handoff_id}" "$(cat "${RUNTIME_DIR}/handoff_body.txt")
Still waiting for an operator; last checked ${now}.

<!-- ai:unblock-wait:v1 item=${ITEM} reason=operator_handoff run=${handoff_run} -->" \
					|| unblock_log "item=${ITEM} op=handoff_refresh outcome=failed"
			fi
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} outcome=skip reason=operator_handoff_pending run=${handoff_run}"
			return 0
		fi
		if jq -e '.status == "ok"' "${protected_file}" >/dev/null 2>&1; then
			unblock_protected_context_merge || true
		fi
	fi

	local -a decide_args=(decide --item "${ITEM}" --stop "${ITEM_STOP}" --fingerprint "${fp}" --comments-file "${RUNTIME_DIR}/item_comments.json"
		--trusted-login "${UNBLOCK_LOGIN}" --now "${now}" --kind "${ITEM_KIND}" --rejection-file "${RUNTIME_DIR}/rejection.json")
	[ -n "${last_activity}" ] && decide_args+=(--last-activity "${last_activity}")
	unblock_wait_enabled || decide_args+=(--wait-disabled)
	unblock_cancel_enabled || decide_args+=(--cancel-disabled)
	[ "${UNBLOCK_BASE_DELIVERED_READY:-false}" = "true" ] && decide_args+=(--base-delivered-ready)
	# #10383: a hold on an escalated fix-up is a terminal host fact.
	[ -n "${unblock_host_terminal}" ] && decide_args+=(--host-terminal "${unblock_host_terminal}")
	# Chain depth cap (unblock_ledger.py MAX_CHAIN_DEPTH): the depth is read
	# from the title of the issue a trusted PR implements, else the item's own.
	# One argv element (`--chain-title=<value>`), so a title that starts with
	# `-` is never parsed by argparse as an option.
	decide_args+=("--chain-title=$(jq -r '(.chain_title // .title // "") | tostring' "${RUNTIME_DIR}/context.json" 2>/dev/null | head -n 1 || true)")
	# An ai:security issue never gets accept_with_followup on its menu (#6541);
	# unblock_actions.py refuses it again if this flag is ever missing.
	if [ "${ITEM_KIND}" = "issue" ] && jq -e 'index("ai:security") != null' "${RUNTIME_DIR}/labels.json" >/dev/null 2>&1; then
		decide_args+=(--security-issue)
	fi
	if [[ "${tracking}" =~ ^[0-9]+$ ]]; then
		if [ "${tracking}" = "${ITEM}" ]; then
			cp "${RUNTIME_DIR}/item_comments.json" "${RUNTIME_DIR}/project_comments.json"
		else
			if ! unblock_fetch_comments "${tracking}" "${RUNTIME_DIR}/project_comments.json"; then
				unblock_log "item=${ITEM} outcome=skip reason=project_comments_unavailable"
				return 0
			fi
		fi
		if ! jq -e --arg login "${UNBLOCK_LOGIN}" '[.[] | select((.user.login // "") == $login)]' \
			"${RUNTIME_DIR}/project_comments.json" > "${RUNTIME_DIR}/project_state_comments.json"; then
			unblock_log "item=${ITEM} outcome=skip reason=project_ledger_unreadable detail=state_filter"
			return 0
		fi
		if [ "${tracking}" != "${ITEM}" ]; then
			if [ "${ITEM_KIND}" = "issue" ] || [ "${ITEM_KIND}" = "pr" ]; then
				if ! unblock_py "${SUPPORT_DIR}/scripts/orchestrate_state_v2.py" extract --comments-json "${RUNTIME_DIR}/project_state_comments.json" > "${RUNTIME_DIR}/project_binding.json" 2>/dev/null \
					|| ! unblock_state_lists_issue "${binding_issue}" "${RUNTIME_DIR}/project_binding.json"; then
					unblock_log "item=${ITEM} outcome=skip reason=project_binding_unverified"
					return 0
				fi
			fi
			# Restore any item verdict whose project copy failed to post. Do not
			# decide from an incomplete project-wide round ledger this run.
			local missing_project_markers unblock_marker_entry
			if ! missing_project_markers="$(jq -r --arg login "${UNBLOCK_LOGIN}" --arg item "${ITEM}" \
				--slurpfile project "${RUNTIME_DIR}/project_comments.json" '
				[$project[0][]? | select((.user.login // "") == $login) | ((.body // "") | split("\n") | map(select(length > 0)) | last // "" | rtrimstr("\r"))] as $known
				| [.[] | select((.user.login // "") == $login)
				   | ((.body // "") | split("\n") | map(select(length > 0)) | last // "" | rtrimstr("\r"))
				   | select(startswith("<!-- ai:unblock:v1 item=" + $item + " ") and endswith(" -->"))
				   | select(. as $entry | ($known | index($entry)) == null)] | unique | .[]
			' "${RUNTIME_DIR}/item_comments.json")"; then
				unblock_log "item=${ITEM} outcome=skip reason=project_ledger_unreadable"
				return 0
			fi
			if [ -n "${missing_project_markers}" ]; then
				while IFS= read -r unblock_marker_entry; do
					if ! gh api "repos/${REPOSITORY}/issues/${tracking}/comments" -f body="Reconciled unblock judge verdict on #${ITEM}.

${unblock_marker_entry}" >/dev/null 2>&1; then
						unblock_log "item=${ITEM} outcome=skip reason=project_ledger_repair_failed"
						return 0
					fi
				done <<< "${missing_project_markers}"
				unblock_log "item=${ITEM} outcome=skip reason=project_ledger_repaired"
				return 0
			fi
		fi
		# Issue #11795: the project's trusted state fields an accept_with_followup
		# follow-up reads to name the integration branch. An issue or PR item
		# already extracted (and bound) project_binding.json above; the tracking
		# issue itself is extracted here, locally (no API call). Fail open: on any
		# failure context.json is left as it was, so no branch line is added.
		# A trusted PR's base ref comes from the pulls read above, and a bound
		# child issue's body (its own `Integration branch:` line) from item.json;
		# unblock_actions.py validates both and keeps only a branch equal to
		# orchestrator/project-<tracking>.
		local project_branch_state_ok=true project_pr_base_ref="" project_item_body="false"
		if [ "${tracking}" = "${ITEM}" ]; then
			unblock_py "${SUPPORT_DIR}/scripts/orchestrate_state_v2.py" extract --comments-json "${RUNTIME_DIR}/project_state_comments.json" \
				> "${RUNTIME_DIR}/project_binding.json" 2>/dev/null || project_branch_state_ok=false
		fi
		if [ "${ITEM_KIND}" = "pr" ] && [ "${pr_trusted}" = "true" ]; then
			project_pr_base_ref="$(jq -r '.base.ref // "" | strings' <<< "${pr_json}" 2>/dev/null | head -n 1 || true)"
		fi
		if [ "${ITEM_KIND}" = "issue" ] && [ "${binding_issue}" = "${ITEM}" ]; then
			project_item_body="true"
		fi
		if [ "${project_branch_state_ok}" != "true" ] \
			|| ! jq --slurpfile state "${RUNTIME_DIR}/project_binding.json" --arg pr_base "${project_pr_base_ref}" --slurpfile item "${RUNTIME_DIR}/item.json" --arg item_body "${project_item_body}" '. + {
				project_integration_branch: (($state[0].integration_branch | strings) // null),
				project_status: (($state[0].status | strings) // null),
				project_final_merge_status: (($state[0].final_merge_status | strings) // null),
				project_final_merge_error: (($state[0].final_merge_error | strings) // null)
			}
			+ (if $pr_base == "" then {} else {project_pr_base_branch: $pr_base} end)
			+ (if $item_body == "true" and (($item[0].body // null) | type) == "string" then {project_item_body: $item[0].body} else {} end)' "${RUNTIME_DIR}/context.json" > "${RUNTIME_DIR}/context_project_branch.json" 2>/dev/null \
			|| ! mv -f "${RUNTIME_DIR}/context_project_branch.json" "${RUNTIME_DIR}/context.json"; then
			rm -f "${RUNTIME_DIR}/context_project_branch.json"
			unblock_log "item=${ITEM} op=project_branch_context outcome=unavailable"
		fi
		decide_args+=(--project-comments-file "${RUNTIME_DIR}/project_comments.json")
	fi
	if ! unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" "${decide_args[@]}" > "${RUNTIME_DIR}/decision.json"; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} outcome=skip reason=decide_failed"
		return 0
	fi
	terminal="$(jq -r '.terminal' "${RUNTIME_DIR}/decision.json")"

	if [ "${terminal}" = "true" ] && [ -n "${unblock_host_terminal}" ] \
		&& [ "$(jq -r '.terminal_reason // ""' "${RUNTIME_DIR}/decision.json")" = "${unblock_host_terminal}" ]; then
		jq -n --arg reason "Fix-up #${unblock_host_terminal_ref} is blocked and escalated to an operator, so this item no longer waits for it. $(jq -r '"Terminal: " + .terminal_reason + " (" + (.item_rounds | tostring) + " round(s) on this item)."' "${RUNTIME_DIR}/decision.json")" \
			'{verdict: "close", reason: ($reason + " A person must clear the block on the fix-up or decide this item directly.")}' > "${RUNTIME_DIR}/verdict_raw.json"
	elif [ "${terminal}" = "true" ]; then
		jq -n --arg reason "$(jq -r '"Terminal: " + .terminal_reason + " (" + (.item_rounds | tostring) + " round(s) on this item)."' "${RUNTIME_DIR}/decision.json")" \
			'{verdict: "close", reason: ($reason + " The unblock judge has no verdict left that could clear this block.")}' > "${RUNTIME_DIR}/verdict_raw.json"
	else
		# Issue #11273 (re-issue of #11203): a project the integration lifetime
		# cap ended is resumed, held on its integration PR (pr_mergeable) or
		# parked by the host; the model is never asked, so it can never answer
		# with a placeholder operator_step nobody can complete.
		local integration_cap_rc=0
		unblock_integration_cap_route "${project_failed_substituted}" || integration_cap_rc=$?
		if [ "${integration_cap_rc}" -eq 2 ]; then
			return 0
		elif [ "${integration_cap_rc}" -ne 0 ]; then
			unblock_cancel_context "${tracking}"
			unblock_ask_model || return 0
		fi
	fi
	# Issue #10754: a PR head with a trusted non-retryable review failure cap
	# makes the review gate skip every review on it, so retry_budget would be
	# a silent no-op. head-cap reads only the comments fetched above (no API
	# call); any failure writes {} and validation runs as before (fail open).
	local head_cap_reason="" head_cap_non_retryable="false" head_cap_outcome=""
	echo '{}' > "${RUNTIME_DIR}/pr_head.json"
	if [ "${ITEM_KIND}" = "pr" ] && [ "${UNBLOCK_PR_HEAD_CAP_CHECK_ENABLED}" != "false" ] && [[ "${head_sha:-}" =~ ^[0-9a-f]{40}$ ]]; then
		if unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" head-cap --item "${ITEM}" --head-sha "${head_sha}" \
			--comments-file "${RUNTIME_DIR}/item_comments.json" --trusted-login "${UNBLOCK_LOGIN}" > "${RUNTIME_DIR}/pr_head.json" 2>/dev/null \
			&& jq -e 'type == "object" and (.status == "capped" or .status == "none")' "${RUNTIME_DIR}/pr_head.json" >/dev/null 2>&1; then
			head_cap_outcome="$(jq -r '.status' "${RUNTIME_DIR}/pr_head.json")"
			head_cap_reason="$(jq -r '.reason // ""' "${RUNTIME_DIR}/pr_head.json" | tr -cd 'a-z0-9_' | cut -c1-80)"
			[ "$(jq -r '.non_retryable == true' "${RUNTIME_DIR}/pr_head.json")" = "true" ] && head_cap_non_retryable="true"
		else
			echo '{}' > "${RUNTIME_DIR}/pr_head.json"
			head_cap_outcome="unavailable"
		fi
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=head_cap_check outcome=${head_cap_outcome} reason=${head_cap_reason:-none} non_retryable=${head_cap_non_retryable}"
	fi
	local -a validate_args=()
	local validate_ok="false" sandbox_reasked="false" validate_err sandbox_reason linked_reason=""
	# At most two passes: a verdict whose instructions need network or remote
	# access (sandbox_incompatible:<id>) gets one re-ask; anything else, or a
	# second refusal, falls through to the invalid_verdict handling below.
	while :; do
		validate_args=(validate --verdict-file "${RUNTIME_DIR}/verdict_raw.json" --decision-file "${RUNTIME_DIR}/decision.json" --repo "${REPOSITORY}" --rejection-file "${RUNTIME_DIR}/rejection.json")
		if [ "${ITEM_STOP}" = "destructive-blocked" ] && [ "${ITEM_KIND}" = "issue" ] \
			&& jq -e '.verdict == "override_guard"' "${RUNTIME_DIR}/verdict_raw.json" >/dev/null 2>&1; then
			if unblock_rejection_snapshot; then
				validate_args+=(--rejected-deletions-file "${RUNTIME_DIR}/rejected_deletions.json")
			fi
		fi
		if [ "${UNBLOCK_INSTRUCTION_SANDBOX_CHECK_ENABLED}" != "false" ]; then
			validate_args+=(--sandbox-check)
		fi
		# Issue #10149: an open pull request already carries the issue's work.
		if jq -e '(.number | type) == "number"' "${RUNTIME_DIR}/linked_pr.json" >/dev/null 2>&1; then
			validate_args+=(--linked-pr-file "${RUNTIME_DIR}/linked_pr.json")
		fi
		# Issue #10754: head-cap output for a PR item.
		if jq -e 'type == "object" and (.status | type) == "string"' "${RUNTIME_DIR}/pr_head.json" >/dev/null 2>&1; then
			validate_args+=(--pr-head-file "${RUNTIME_DIR}/pr_head.json")
		fi
		# Issue #11754: the base-commit evidence a base_delivered verdict is checked against.
		if [ "${UNBLOCK_BASE_DELIVERED_READY:-false}" = "true" ] && [ -s "${RUNTIME_DIR}/base_commits.json" ]; then
			validate_args+=(--base-commits-file "${RUNTIME_DIR}/base_commits.json")
		fi
		if unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" "${validate_args[@]}" > "${RUNTIME_DIR}/verdict.json"; then
			validate_ok="true"
			break
		fi
		validate_err="$(jq -r '.error // ""' "${RUNTIME_DIR}/verdict.json" 2>/dev/null || true)"
		# Issue #10149: a verdict that would re-implement the work of the
		# issue's open pull request gets the same single re-ask.
		if [[ "${validate_err}" == linked_open_pr:* ]]; then
			linked_reason="$(printf '%s' "${validate_err#linked_open_pr:}" | tr -cd '0-9' | cut -c1-20)"
			if [ "${sandbox_reasked}" = "true" ] || [ "${terminal}" = "true" ]; then
				unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} op=linked_pr_check outcome=refused_after_reask reason=linked_open_pr pr=${linked_reason}"
				break
			fi
			sandbox_reasked="true"
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} op=linked_pr_check outcome=reasked reason=linked_open_pr pr=${linked_reason}"
			UNBLOCK_JUDGE_REASK_NOTE="Your previous verdict was refused: issue has open pull request #${linked_reason} carrying the work; retry_budget and reissue would re-implement it. Judge from the diff, or use wait on that pull request."
			if ! unblock_ask_model; then
				unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} op=linked_pr_check outcome=refused_after_reask reason=ask_failed"
				return 0
			fi
			continue
		fi
		# Issue #11754: a base_delivered claim without full evidence gets one
		# re-ask; a second refusal falls through to today's handling.
		if [[ "${validate_err}" == base_delivered:* ]]; then
			local base_delivered_reason
			base_delivered_reason="$(printf '%s' "${validate_err#base_delivered:}" | tr -cd 'a-z_' | cut -c1-40)"
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=base_delivered outcome=refused reason=${base_delivered_reason:-unknown}"
			if [ "${sandbox_reasked}" = "true" ] || [ "${terminal}" = "true" ]; then
				break
			fi
			sandbox_reasked="true"
			UNBLOCK_JUDGE_REASK_NOTE="Your previous base_delivered verdict was refused (${base_delivered_reason:-unknown}): delivered_by.pr must be a pull request listed in base_commits.commits, and every acceptance item must be delivered with evidence. If the base does not fully deliver the issue, pick another verdict."
			if ! unblock_ask_model; then
				return 0
			fi
			continue
		fi
		# Issue #10754: retry_budget on a capped PR head changes nothing.
		if [[ "${validate_err}" == head_capped_non_retryable:* ]]; then
			local capped_reason capped_head12
			capped_reason="$(printf '%s' "${validate_err#head_capped_non_retryable:}" | tr -cd 'a-z0-9_' | cut -c1-80)"
			capped_head12="$(printf '%s' "${head_sha:-}" | cut -c1-12)"
			if [ "${sandbox_reasked}" = "true" ] || [ "${terminal}" = "true" ]; then
				unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} op=head_cap_check outcome=refused_after_reask reason=head_capped_non_retryable cap=${capped_reason}"
				unblock_tg WARNING "Unblock judge: PR #${ITEM} head ${capped_head12} is capped (${capped_reason}) and no automated route was chosen; it needs a push by hand."
				break
			fi
			sandbox_reasked="true"
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} op=head_cap_check outcome=reasked reason=head_capped_non_retryable cap=${capped_reason}"
			UNBLOCK_JUDGE_REASK_NOTE="Your previous verdict was refused: the PR head ${capped_head12} carries a non-retryable review failure cap (${capped_reason}), so the review gate skips any review on that head and retry_budget would change nothing. Pick a verdict that changes the head: descope (an implement fix-up that pushes a new commit to the PR head, only for paths in the linked issue's files_touched), or operator_step when nothing automated can edit the path. Do not answer wait: a hold on this head never ends, because nothing pushes a new commit."
			if ! unblock_ask_model; then
				unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} op=head_cap_check outcome=refused_after_reask reason=ask_failed"
				return 0
			fi
			continue
		fi
		# Issue #10754: a PR retry_budget whose instructions need the review
		# editor to write a path its sandbox never admits.
		if [[ "${validate_err}" == review_editor_path_excluded:* ]]; then
			local excluded_path
			excluded_path="$(printf '%s' "${validate_err#review_editor_path_excluded:}" | tr -cd 'A-Za-z0-9._/-' | cut -c1-120)"
			if [ "${sandbox_reasked}" = "true" ] || [ "${terminal}" = "true" ]; then
				unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} op=instruction_sandbox_check outcome=refused_after_reask reason=review_editor_path_excluded path=${excluded_path}"
				break
			fi
			sandbox_reasked="true"
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} op=instruction_sandbox_check outcome=reasked reason=review_editor_path_excluded path=${excluded_path}"
			UNBLOCK_JUDGE_REASK_NOTE="Your previous verdict was refused: the review editor sandbox cannot write ${excluded_path}, so a review retry cannot make that change. Do not name that path in retry_budget instructions at all; use descope (an implement fix-up on the PR head) or operator_step instead."
			if ! unblock_ask_model; then
				unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} op=instruction_sandbox_check outcome=refused_after_reask reason=ask_failed"
				return 0
			fi
			continue
		fi
		if [[ "${validate_err}" != sandbox_incompatible:* ]]; then
			# A re-asked answer that fails for another reason still closes the re-ask in the log.
			[ "${sandbox_reasked}" = "true" ] && unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} op=instruction_sandbox_check outcome=refused_after_reask reason=other"
			break
		fi
		sandbox_reason="$(printf '%s' "${validate_err#sandbox_incompatible:}" | tr -cd 'a-z_' | cut -c1-40)"
		if [ "${sandbox_reasked}" = "true" ] || [ "${terminal}" = "true" ]; then
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} op=instruction_sandbox_check outcome=refused_after_reask reason=${sandbox_reason}"
			break
		fi
		sandbox_reasked="true"
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} op=instruction_sandbox_check outcome=reasked reason=${sandbox_reason}"
		UNBLOCK_JUDGE_REASK_NOTE="Your previous verdict was refused: its instructions need network or remote access (${sandbox_reason}). The implementer has none. Rewrite them using only the Implementer environment above, and do not name a git fetch/pull/push/clone, an origin/ ref, a package install, curl/wget or gh at all, not even to forbid it."
		if ! unblock_ask_model; then
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} op=instruction_sandbox_check outcome=refused_after_reask reason=ask_failed"
			return 0
		fi
	done
	# Issue #11082: a `cancelled` verdict acts only on evidence the pipeline
	# re-checked itself. Evidence that does not hold is a refused answer (the
	# counted invalid_verdict marker below, no re-ask, so never a fallback
	# verdict such as operator_step); a failed read posts the uncounted marker.
	local cancel_wait_detail="" cancel_rc=0
	if [ "${validate_ok}" = "true" ] && [ "$(jq -r '.verdict // ""' "${RUNTIME_DIR}/verdict.json" 2>/dev/null)" = "cancelled" ]; then
		unblock_verify_cancel_evidence "${tracking}" || cancel_rc=$?
		if [ "${cancel_rc}" -ne 0 ]; then
			validate_ok="false"
			cancel_wait_detail="$(printf '%s' "${UNBLOCK_CANCEL_DETAIL:-unknown}" | tr -cd 'a-z_' | cut -c1-40)"
			jq -n --arg error "cancel_evidence_missing:${cancel_wait_detail}" '{error: $error}' > "${RUNTIME_DIR}/verdict.json"
			[ "${cancel_rc}" -eq 2 ] && UNBLOCK_JUDGE_MODEL_NO_ANSWER="true"
		fi
	elif [ "${validate_ok}" != "true" ] && [[ "${validate_err:-}" == cancel_evidence_missing:* ]]; then
		cancel_wait_detail="$(printf '%s' "${validate_err#cancel_evidence_missing:}" | tr -cd 'a-z_' | cut -c1-40)"
		UNBLOCK_CANCEL_KIND="$(jq -r '(.evidence.kind? // "none") | if . == "plan" or . == "comment" then . else "none" end' "${RUNTIME_DIR}/verdict_raw.json" 2>/dev/null || echo none)"
	fi
	if [ -n "${cancel_wait_detail}" ]; then
		echo "UNBLOCK_JUDGE_CANCELLED item=${ITEM} evidence=${UNBLOCK_CANCEL_KIND:-none} outcome=wait reason=cancel_evidence_missing detail=${cancel_wait_detail}"
	fi
	if [ "${validate_ok}" != "true" ]; then
		# Issue #12584: name the refused verdict on the skip line. The value is
		# model-written, so only a sanitized [a-z_] token (ASCII capitals
		# lowercased first, at most 32 characters, or none) reaches the log.
		local invalid_verdict_name
		invalid_verdict_name="$(jq -r '(.verdict // "none") | tostring' "${RUNTIME_DIR}/verdict_raw.json" 2>/dev/null | head -n 1 | tr 'A-Z' 'a-z' | tr -cd 'a-z_' | cut -c1-32)"
		[ -n "${invalid_verdict_name}" ] || invalid_verdict_name="none"
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} outcome=skip reason=invalid_verdict detail=$(jq -r '.error // ""' "${RUNTIME_DIR}/verdict.json" | tr ' ' '_' | cut -c1-120) verdict=${invalid_verdict_name}"
		# A refused answer is not a round, so no other terminal condition can
		# ever hold for it. Once INVALID_VERDICT_PARK_AFTER refusals in a row
		# (this one included) hit the same block, take the ledger's terminal
		# close, which parks the item for a person with one CRITICAL page
		# (tele-funtoken-msg-scoring#4770 was retried silently every 6 hours).
		local invalid_park="false" invalid_text invalid_marker
		# A model or isolation failure (no answer at all) is not a refused
		# answer: post the older, uncounted marker so an outage cannot park items.
		invalid_marker="<!-- ai:unblock-wait:v1 item=${ITEM} reason=invalid_verdict stop=${ITEM_STOP} fingerprint=${fp} -->"
		if [ "${UNBLOCK_JUDGE_MODEL_NO_ANSWER}" = "true" ]; then
			invalid_marker="<!-- ai:unblock-wait:v1 item=${ITEM} reason=invalid_verdict -->"
		elif [ "${terminal}" != "true" ] \
			&& jq -e '((.invalid_verdict_streak // 0) + 1) >= (.invalid_verdict_park_after // 2)' "${RUNTIME_DIR}/decision.json" >/dev/null 2>&1; then
			invalid_park="true"
		fi
		invalid_text="The unblock judge could not reach a valid verdict this time and will try again later."
		[ "${invalid_park}" = "true" ] && invalid_text="The unblock judge could not reach a valid verdict on this block again."
		if [ -n "${cancel_wait_detail}" ] && [ "${invalid_park}" != "true" ]; then
			invalid_text="The unblock judge's \`cancelled\` verdict was not applied: its evidence could not be verified (${cancel_wait_detail}). The item keeps its block and uses no round; the judge decides again later."
		fi
		# One attempt only: the streak counts each posted marker, so retrying a
		# create whose response was lost could post two and park after one refusal.
		# A failed write is logged and paged instead.
		local invalid_record_rc=0
		gh api "repos/${REPOSITORY}/issues/${ITEM}/comments" -f body="${invalid_text}

${invalid_marker}" >/dev/null 2>&1 || invalid_record_rc=$?
		if [ "${invalid_record_rc}" -ne 0 ]; then
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} op=invalid_verdict_record outcome=failed reason=record_failed rc=${invalid_record_rc}"
			[ "${invalid_park}" != "true" ] && [ "${UNBLOCK_JUDGE_MODEL_NO_ANSWER}" != "true" ] && unblock_tg WARNING "Unblock judge could not record a refused answer on #${ITEM} (${ITEM_STOP}); refused answers are not counted until this write succeeds, so the item cannot be parked for a person yet."
		fi
		if [ "${invalid_park}" != "true" ]; then
			return 0
		fi
		if ! unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" "${decide_args[@]}" --pending-invalid-verdicts 1 > "${RUNTIME_DIR}/decision.json" \
			|| ! jq -e '.terminal == true and .terminal_reason == "invalid_verdicts"' "${RUNTIME_DIR}/decision.json" >/dev/null 2>&1; then
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} op=invalid_verdict_park outcome=skip reason=decide_failed"
			[ "${invalid_record_rc}" -ne 0 ] && unblock_tg WARNING "Unblock judge could not record a refused answer on #${ITEM} (${ITEM_STOP}) and could not park it for a person (decide_failed); it will be retried, but refused answers are not counted until the write succeeds."
			return 0
		fi
		terminal="true"
		jq -n --arg reason "$(jq -r '"Terminal: invalid_verdicts (" + (.invalid_verdict_streak | tostring) + " refused answers in a row on this block, " + (.item_rounds | tostring) + " round(s) on this item)."' "${RUNTIME_DIR}/decision.json")" \
			'{verdict: "close", reason: ($reason + " The unblock judge could not produce a usable verdict, so a person must decide.")}' > "${RUNTIME_DIR}/verdict_raw.json"
		if ! unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" validate --verdict-file "${RUNTIME_DIR}/verdict_raw.json" \
			--decision-file "${RUNTIME_DIR}/decision.json" --repo "${REPOSITORY}" --rejection-file "${RUNTIME_DIR}/rejection.json" > "${RUNTIME_DIR}/verdict.json"; then
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} op=invalid_verdict_park outcome=skip reason=validate_failed"
			[ "${invalid_record_rc}" -ne 0 ] && unblock_tg WARNING "Unblock judge could not record a refused answer on #${ITEM} (${ITEM_STOP}) and could not park it for a person (validate_failed); it will be retried, but refused answers are not counted until the write succeeds."
			return 0
		fi
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} op=invalid_verdict_park outcome=terminal streak=$(jq -r '.invalid_verdict_streak' "${RUNTIME_DIR}/decision.json")"
	fi
	verdict_name="$(jq -r '.verdict' "${RUNTIME_DIR}/verdict.json")"
	if [ "${untrusted_project_pr}" = "true" ] && [[ ! "${verdict_name}" =~ ^(reissue|descope|operator_step|accept_with_followup|close)$ ]]; then
		unblock_log "item=${ITEM} outcome=skip reason=project_binding_unverified detail=untrusted_pr_verdict"
		return 0
	fi
	# #10796: a watchdog-stall item has no block label whose presence proves the
	# stall persists, so every verdict on it (the `wait` hold, a retry that posts
	# /approved or /reclarify or dispatches a review, a close) is acted on only
	# after a fresh recheck, before its first side effect.
	if [ "${watchdog_stall_substituted}" = "true" ] && ! unblock_watchdog_stall_recheck; then
		return 0
	fi
	if [ "${verdict_name}" = "wait" ]; then
		# A hold, not a round: no ai:unblock:v1 marker and no project copy, so
		# it never counts toward the caps. The item keeps its block.
		local hold_line
		hold_kind="$(jq -r '.hold_kind // ""' "${RUNTIME_DIR}/verdict.json")"
		hold_ref="$(jq -r '.hold_ref // ""' "${RUNTIME_DIR}/verdict.json")"
		# Issue #11512: a workflow_run hold is checked against the workflow's run
		# history before it is posted, so a branch it never runs on is never
		# recorded as an open hold: one other branch in its recent runs replaces
		# it; several end the wait at once (an already-expired marker keeps the
		# scan throttle and MAX_HOLDS_PER_ITEM working). Unclear evidence keeps it.
		# The CORRECTED line is logged only once the corrected hold is posted.
		local wait_wb_corrected="" wait_wb_corrected_note=""
		if [ "${hold_kind}" = "workflow_run" ] && [[ "${hold_ref}" == *@* ]]; then
			local wait_wb_json wait_wb_decision wait_wb_file wait_wb_branch wait_wb_to wait_wb_count wait_wb_note wait_wb_line
			wait_wb_file="${hold_ref%%@*}"
			wait_wb_branch="${hold_ref#*@}"
			wait_wb_json="$(unblock_workflow_run_branch_check "${wait_wb_file}" "${wait_wb_branch}")"
			wait_wb_decision="$(jq -r '.decision // "keep"' <<< "${wait_wb_json}" 2>/dev/null || true)"
			case "${wait_wb_decision}" in
				correct)
					wait_wb_to="$(jq -r '.to // ""' <<< "${wait_wb_json}" 2>/dev/null || true)"
					if [ -n "${wait_wb_to}" ]; then
						# hold-marker below validates the corrected ref.
						wait_wb_corrected="UNBLOCK_HOLD_BRANCH_CORRECTED item=${ITEM} file=${wait_wb_file} from=${wait_wb_branch} to=${wait_wb_to}"
						wait_wb_corrected_note="Workflow \`${wait_wb_file}\` has not run on \`${wait_wb_branch}\` in the last $(( $(unblock_wait_max_hours) / 24 )) days and its recent runs are all on \`${wait_wb_to}\`, so the unblock judge recorded this hold on that branch."
						hold_ref="${wait_wb_file}@${wait_wb_to}"
					fi
					;;
				reject)
					wait_wb_count="$(jq -r '.observed_count // 0' <<< "${wait_wb_json}" 2>/dev/null | tr -cd '0-9' | cut -c1-6)"
					wait_wb_note="$(unblock_workflow_run_branch_reject_note "${wait_wb_json}" "${wait_wb_file}" "${wait_wb_branch}")"
					echo "UNBLOCK_HOLD_BRANCH_REJECTED item=${ITEM} file=${wait_wb_file} branch=${wait_wb_branch} observed=${wait_wb_count:-0}"
					wait_wb_line="$(unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" hold-marker --item "${ITEM}" --kind workflow_run \
						--ref "${hold_ref}" --state expired 2>/dev/null | jq -r '.marker // empty' 2>/dev/null || true)"
					if [ -z "${wait_wb_line}" ] || ! gh api "repos/${REPOSITORY}/issues/${ITEM}/comments" -f body="## Unblock judge: \`wait\` not recorded

The judge asked to wait for $(unblock_hold_description workflow_run "${hold_ref}"). ${wait_wb_note} Nothing is resumed; the unblock judge decides again later.

${wait_wb_line}" >/dev/null 2>&1; then
						unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} verdict=wait outcome=skip reason=record_failed"
						# No marker was written, so the scan throttle does not hold: say so.
						unblock_tg WARNING "Unblock judge: #${ITEM} wait on ${hold_ref} names a branch the workflow has not run on lately and could not be recorded as ended; nothing was resumed, but the item may be judged again on every scan until a post succeeds (${REPOSITORY})."
						return 0
					fi
					unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} verdict=wait outcome=skip reason=hold_branch_rejected"
					return 0
					;;
			esac
		fi
		# #10881: `delivers` stands only for a pull request on this issue's
		# trusted cross-reference list (same repository, trusted author), so
		# model text alone never picks the pull request that closes the issue.
		hold_delivers="false"
		local -a hold_marker_args=(hold-marker --item "${ITEM}" --kind "${hold_kind}" --ref "${hold_ref}")
		if [ "$(jq -r 'if .hold_delivers == true then "true" else "false" end' "${RUNTIME_DIR}/verdict.json" 2>/dev/null)" = "true" ] \
			&& [ "${hold_kind}" = "pr_on_branch" ]; then
			local delivers_pr="${hold_ref%%@*}" delivers_drop_reason="pr_not_cross_referenced"
			if [[ "${delivers_pr}" =~ ^[1-9][0-9]{0,8}$ ]] \
				&& jq -e --argjson n "${delivers_pr}" '.status == "ok" and any(.prs[]?; .number == $n)' "${RUNTIME_DIR}/cross_ref_prs.json" >/dev/null 2>&1; then
				hold_delivers="true"
				hold_marker_args+=(--delivers)
			else
				# Name the real cause: no list at all is not an untrusted PR.
				if ! unblock_hold_delivered_close_enabled; then
					delivers_drop_reason="disabled"
				elif ! jq -e '.status == "ok"' "${RUNTIME_DIR}/cross_ref_prs.json" >/dev/null 2>&1; then
					delivers_drop_reason="cross_ref_unavailable"
				fi
				unblock_log "item=${ITEM} op=hold_delivered outcome=dropped reason=${delivers_drop_reason} pr=$(printf '%s' "${delivers_pr}" | tr -cd '0-9' | cut -c1-20)"
				# unblock_ledger.py validate lets a delivers wait reuse a condition
				# an ordinary hold already met; without the flag that would be an
				# ordinary hold on a met condition, whose next check resumes the
				# item again (the #986 re-implement loop). Post the hold already
				# expired instead: it cannot resume the item, but its marker keeps
				# the scan's recent-marker throttle and MAX_HOLDS_PER_ITEM working,
				# so the item is not re-judged on every tick.
				if jq -e --arg c "pr_on_branch:${hold_ref}" '(.holds_met // []) | index($c) != null' "${RUNTIME_DIR}/decision.json" >/dev/null 2>&1; then
					local met_hold_line
					met_hold_line="$(unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" hold-marker --item "${ITEM}" --kind pr_on_branch \
						--ref "${hold_ref}" --state expired 2>/dev/null | jq -r '.marker // empty' 2>/dev/null || true)"
					if [ -z "${met_hold_line}" ] || ! gh api "repos/${REPOSITORY}/issues/${ITEM}/comments" -f body="## Unblock judge: \`wait\` not recorded

The judge asked to wait for $(unblock_hold_description pr_on_branch "${hold_ref}"), which this item already saw met, and that pull request could not be recorded as delivering this item (${delivers_drop_reason}). Nothing is resumed; the unblock judge decides again later.

${met_hold_line}" >/dev/null 2>&1; then
						unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} verdict=wait outcome=skip reason=record_failed"
						# No marker was written, so the scan throttle does not hold: say so.
						unblock_tg WARNING "Unblock judge: #${ITEM} delivers wait on an already-met ${hold_ref} could not be recorded (${delivers_drop_reason}); nothing was resumed, but the item may be judged again on every scan until a post succeeds (${REPOSITORY})."
					fi
					unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} op=hold_delivered ref=${hold_ref} outcome=skip reason=condition_already_met"
					return 0
				fi
			fi
		fi
		hold_line="$(unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" "${hold_marker_args[@]}" | jq -r '.marker // empty')"
		if [ -z "${hold_line}" ]; then
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} verdict=wait outcome=skip reason=marker_failed"
			return 0
		fi
		hold_desc="$(unblock_hold_description "${hold_kind}" "${hold_ref}")"
		comment_body="$(jq -r --arg desc "${hold_desc}" --arg days "$(( $(unblock_wait_max_hours) / 24 ))" --arg marker "${hold_line}" '
			"## Unblock judge: `wait`\n\nReason: " + .reason + "\n\n"
			+ "Waiting for " + $desc + ". This item keeps its block and the hold uses no round: the unblock judge checks again on its next runs, posts the resume command once the condition holds, and decides again after " + $days + " days.\n\n"
			+ (if $wbnote != "" then $wbnote + "\n\n" else "" end)
			+ (if $delivers == "true" then "That pull request delivers this item, so the unblock judge closes it as completed once that holds.\n\n" else "" end)
			+ $marker
		' --arg delivers "${hold_delivers}" --arg wbnote "${wait_wb_corrected_note}" "${RUNTIME_DIR}/verdict.json")"
		if ! hold_post_json="$(gh api "repos/${REPOSITORY}/issues/${ITEM}/comments" -f body="${comment_body}" 2>/dev/null)"; then
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} verdict=wait outcome=skip reason=record_failed"
			return 0
		fi
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} verdict=wait op=hold hold=${hold_kind} ref=${hold_ref} outcome=held"
		[ -z "${wait_wb_corrected}" ] || echo "${wait_wb_corrected}"
		# Issue #10754: a hold on a non-retryable capped PR head changes nothing
		# the review gate sees, so the stall is never silent: warn once per hold.
		if [ "${head_cap_non_retryable:-false}" = "true" ]; then
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} op=head_cap_check outcome=held_on_capped_head reason=head_capped_non_retryable cap=${head_cap_reason:-unknown}"
			unblock_tg WARNING "Unblock judge: PR #${ITEM} head $(printf '%s' "${head_sha:-}" | cut -c1-12) is capped (${head_cap_reason:-unknown}) and the verdict was wait; nothing automated will change the head, so it needs a push by hand."
		fi
		# #10881: a pull request that already delivered the issue closes it on
		# this run (one check of the new hold); otherwise the hold stays open.
		if [ "${hold_delivers}" = "true" ]; then
			hold_new_id="$(jq -r '.id // empty' <<< "${hold_post_json}" 2>/dev/null | head -n 1 || true)"
			if [[ "${hold_new_id}" =~ ^[1-9][0-9]{0,19}$ ]]; then
				rm -f "${RUNTIME_DIR}/hold_met_reason" "${RUNTIME_DIR}/hold_recurrence.json" "${RUNTIME_DIR}/hold_pr_facts.json"
				if [ "$(unblock_hold_condition pr_on_branch "${hold_ref}")" = "met" ]; then
					# The model can take minutes: like a `close` verdict (#6557), close
					# only if a fresh read shows the item still open with the same stop
					# (a resume or a person clearing the block changes it). Otherwise, or on a
					# failed read, the hold stays open for the next run's guarded check.
					# The fresh labels also gate the close scope (ai:check-triage or
					# ai:orchestrator-managed added meanwhile keep the item open).
					local delivered_recheck_stop="" delivered_recheck_read="false"
					# Own file (#10881): the CONSIST-001 gh_retry list names each wrapped read once.
					if gh_retry gh api "repos/${REPOSITORY}/issues/${ITEM}" > "${RUNTIME_DIR}/item_delivered_recheck.json" 2>/dev/null \
						&& jq -e '(.state | type) == "string"' "${RUNTIME_DIR}/item_delivered_recheck.json" >/dev/null 2>&1; then
						delivered_recheck_read="true"
						if [ "$(jq -r '.state // ""' "${RUNTIME_DIR}/item_delivered_recheck.json" 2>/dev/null)" = "open" ] \
							&& jq -e '[.labels[]?.name] | index("ai:check-triage") == null and index("ai:orchestrator-managed") == null' \
								"${RUNTIME_DIR}/item_delivered_recheck.json" >/dev/null 2>&1; then
							local delivered_stop_json=""
							if delivered_stop_json="$(unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" stop \
								--labels-json "$(jq -c '[.labels[]?.name]' "${RUNTIME_DIR}/item_delivered_recheck.json")" 2>/dev/null)"; then
								delivered_recheck_stop="$(jq -r '.stop // ""' <<< "${delivered_stop_json}" 2>/dev/null || true)"
							elif [ "$(jq -r '.error // ""' <<< "${delivered_stop_json}" 2>/dev/null || true)" != "no block label on this item" ]; then
								# Like the `close` recheck: only the ledger's own "no block label"
								# error confirms a change; any other failure keeps the hold open.
								delivered_recheck_read="false"
							fi
						fi
					fi
					if [ -n "${delivered_recheck_stop}" ] && [ "${delivered_recheck_stop}" = "${ITEM_STOP}" ]; then
						unblock_hold_delivered_close "${hold_new_id}" "${hold_ref}" "true" "${tracking}" || true
					else
						unblock_log "item=${ITEM} op=hold hold=pr_on_branch ref=${hold_ref} outcome=skip reason=block_state_changed_or_unavailable"
						# A read that confirms the change ends the hold: the marker keeps no
						# stop, so an open hold would close the item later on a verdict
						# given for the old state. A failed read keeps it open for a retry.
						if [ "${delivered_recheck_read}" = "true" ]; then
							unblock_patch_comment "${hold_new_id}" "Stopped waiting for ${hold_desc} (the item changed while the unblock judge ran); the unblock judge decides again.

<!-- ai:unblock-wait:v1 item=${ITEM} hold=pr_on_branch ref=${hold_ref} delivers=true expired -->" \
								|| unblock_log "item=${ITEM} op=hold hold=pr_on_branch ref=${hold_ref} outcome=skip reason=hold_refresh_failed"
						fi
					fi
				fi
			fi
		fi
		return 0
	fi
	# #10241 (G2): before the round marker, so a refused reissue uses no round
	# and is recorded as a wait (its comment ends in an ai:unblock-wait:v1 marker).
	if [ "${verdict_name}" = "reissue" ] && [ "${ITEM_KIND}" = "issue" ] && [ -z "${tracking}" ] \
		&& unblock_reissue_own_pr_guard "${fp}"; then
		return 0
	fi
	# #10383: before the round marker, so a refused head is recorded as the
	# parking close it becomes, and a failed protection read records nothing.
	if [[ "${verdict_name}" =~ ^(descope|operator_step)$ ]] && [ "${ITEM_KIND}" = "pr" ] && [ -z "${tracking}" ] \
		&& [ "${pr_trusted}" = "true" ] && unblock_fixup_head_routing_enabled; then
		unblock_fixup_head_route || return 0
		verdict_name="$(jq -r '.verdict' "${RUNTIME_DIR}/verdict.json")"
	fi
	round="$(jq -r '.round' "${RUNTIME_DIR}/verdict.json")"
	local -a marker_args=(marker --item "${ITEM}" --stop "${ITEM_STOP}" --fingerprint "${fp}" --verdict "${verdict_name}" --round "${round}")
	[ "$(jq -r '.override // ""' "${RUNTIME_DIR}/verdict.json")" = "bulk_delete" ] && marker_args+=(--override bulk_delete)
	marker_line="$(unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" "${marker_args[@]}" | jq -r '.marker // empty')"
	if [ -z "${marker_line}" ]; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} verdict=${verdict_name} outcome=skip reason=marker_failed"
		return 0
	fi
	# #10796: a watchdog-stall item was rechecked before the verdict's first
	# side effect (unblock_watchdog_stall_recheck above).
	if { [ "${verdict_name}" = "close" ] || [ "${verdict_name}" = "cancelled" ]; } && [ "${watchdog_stall_substituted}" != "true" ]; then
		# Issue #6557: the decision and the model run can be minutes old, so a
		# close is recorded and acted on only against a fresh, verified block
		# state: the item must still be open and still carry the same stop.
		# Comment text never decides this. Any read failure fails closed.
		local recheck_stop_json recheck_stop
		if ! gh_retry gh api "repos/${REPOSITORY}/issues/${ITEM}" > "${RUNTIME_DIR}/item_recheck.json" 2>/dev/null \
			|| ! jq -e '.number' "${RUNTIME_DIR}/item_recheck.json" >/dev/null 2>&1; then
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} verdict=${verdict_name} outcome=skip reason=block_state_recheck_unavailable"
			return 0
		fi
		if [ "$(jq -r '.state' "${RUNTIME_DIR}/item_recheck.json")" != "open" ]; then
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} verdict=${verdict_name} outcome=skip reason=block_state_changed detail=closed"
			return 0
		fi
		if [ "${project_failed_substituted}" != "true" ]; then
			# A failed project without a block label is re-checked against its
			# trusted state just below instead.
			if ! recheck_stop_json="$(unblock_py "${SUPPORT_DIR}/scripts/unblock_ledger.py" stop \
				--labels-json "$(jq -c '[.labels[]?.name]' "${RUNTIME_DIR}/item_recheck.json")" 2>/dev/null)"; then
				# Only the ledger's own "no block label" error means the item was
				# unblocked; any other failure (crash, bad input) is a failed recheck.
				if [ "$(jq -r '.error // ""' <<< "${recheck_stop_json}" 2>/dev/null || true)" = "no block label on this item" ]; then
					unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} verdict=${verdict_name} outcome=skip reason=block_state_changed detail=unblocked"
				else
					unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} verdict=${verdict_name} outcome=skip reason=block_state_recheck_unavailable"
				fi
				return 0
			fi
			recheck_stop="$(jq -r '.stop // ""' <<< "${recheck_stop_json}" 2>/dev/null || true)"
			if [ "${recheck_stop}" != "${ITEM_STOP}" ]; then
				unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} verdict=${verdict_name} outcome=skip reason=block_state_changed detail=stop_changed"
				return 0
			fi
		fi
	fi
	if [ "${project_failed_substituted}" = "true" ]; then
		# The model can take minutes; never record or act on a stale verdict.
		if ! unblock_fetch_comments "${ITEM}" "${RUNTIME_DIR}/item_comments_recheck.json"; then
			unblock_log "item=${ITEM} kind=project outcome=skip reason=project_state_recheck_unavailable"
			return 0
		fi
		if ! project_status="$(unblock_trusted_project_status "${RUNTIME_DIR}/item_comments_recheck.json" "${RUNTIME_DIR}/project_state_trusted.json")"; then
			unblock_log "item=${ITEM} kind=project outcome=skip reason=project_state_unverified stage=recheck"
			return 0
		fi
		if [ "${project_status}" != "failed" ]; then
			unblock_log "item=${ITEM} kind=project outcome=skip reason=project_resumed status=$(printf '%s' "${project_status}" | tr -cd 'a-z_-' | cut -c1-40)"
			return 0
		fi
	fi
	# Issue #11754: a base_delivered comment names the linked PR head it
	# judged (from the hand-over gate), which unblock_base_delivered_held
	# binds the hold to. Empty unless both values are well-formed.
	local bd_judged_pr="" bd_judged_head=""
	if [ "${verdict_name}" = "base_delivered" ]; then
		bd_judged_pr="$(jq -r '.pr // "" | tostring' "${RUNTIME_DIR}/base_delivered_handover.json" 2>/dev/null || true)"
		bd_judged_head="$(jq -r '.head // "" | tostring' "${RUNTIME_DIR}/base_delivered_handover.json" 2>/dev/null || true)"
		if ! [[ "${bd_judged_pr}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${bd_judged_head}" =~ ^[0-9a-f]{40}$ ]]; then
			bd_judged_pr=""
			bd_judged_head=""
		fi
	fi
	comment_body="$(jq -r --arg marker "${marker_line}" --arg bd_pr "${bd_judged_pr}" --arg bd_head "${bd_judged_head}" '
		"## Unblock judge: `" + .verdict + "` (round " + (.round | tostring) + ")\n\nReason: " + .reason + "\n\n"
		+ (if (.instructions // "") != "" then "Instructions: " + .instructions + "\n\n" else "" end)
		+ (if (.answer // "") != "" then "Answer: " + .answer + "\n\n" else "" end)
		+ (if (.paths // []) | length > 0 then "Paths: " + ((.paths // []) | map("`" + . + "`") | join(", ")) + "\n\n" else "" end)
		+ (if (.override // "") == "bulk_delete" then "Approved deletions: " + (.paths | tojson) + "\n\n" else "" end)
		+ (if (.override // "") == "bulk_delete" then "Rejected run: " + (.rejected_run | tostring) + "\n\n" else "" end)
		+ (if (.rejection_run // "") != "" then "Bound to guard rejection from run " + .rejection_run + ".\n\n" else "" end)
		+ (if (.placeholder // "") == "" then ""
			elif (.placeholder | endswith("_UNSET_OPERATOR_STEP")) then "Stays off behind `" + .placeholder + "` until the operator step is done.\n\n"
				+ "Operator step kind: `" + ((.operator_step_kind // "") | if . == "" then "other" else . end) + "`.\n\n"
				+ (if (.operator_instructions // "") != "" then "Operator instructions: " + .operator_instructions + "\n\n" else "" end)
			else "Ships on by default; `" + .placeholder + "=false` turns it off.\n\n" end)
		+ (if (.cancel_evidence.status // "") != "verified" then ""
			elif .cancel_evidence.kind == "plan" then "Evidence: `" + .cancel_evidence.path + "` at `" + .cancel_evidence.ref + "`, lines "
				+ (.cancel_evidence.line_start | tostring) + "-" + (.cancel_evidence.line_end | tostring) + ": \"" + (.cancel_evidence.excerpt // "") + "\"\n\n"
			else "Evidence: comment " + (if (.cancel_evidence.html_url // "") != "" then .cancel_evidence.html_url else "#" + (.cancel_evidence.comment_id | tostring) end)
				+ " by @" + (.cancel_evidence.author // "") + "\n\n" end)
		+ (if .verdict != "base_delivered" then ""
			else "Delivered on the base branch by: #" + (.delivered_by.pr | tostring)
				+ (if (.delivered_by.title // "") != "" then " (" + .delivered_by.title + ")" else "" end) + "\n\n"
				+ "| Acceptance item | Status | Evidence on the base |\n|---|---|---|\n"
				+ ((.acceptance // []) | map("| " + (.item | gsub("\\|"; "/")) + " | " + .status + " | " + (.evidence | gsub("\\|"; "/")) + " |") | join("\n"))
				+ "\n\n"
				+ (if $bd_pr != "" and $bd_head != "" then "Linked pull request: #" + $bd_pr + " at head `" + $bd_head + "`.\n\n" else "" end)
				+ "Nothing was closed: this item is held for a person, who decides whether to close it and its pull request. A new push to that pull request ends the hold.\n\n" end)
		+ $marker
	' "${RUNTIME_DIR}/verdict.json")"
	UNBLOCK_CI_OWNER_STATE=""
	if { [ "${verdict_name}" = "descope" ] || [ "${verdict_name}" = "operator_step" ]; } && [ "${ITEM_KIND}" = "issue" ] && [ -z "${tracking}" ] \
		&& ! jq -e 'index("ai:security") != null' "${RUNTIME_DIR}/labels.json" >/dev/null 2>&1 \
		&& unblock_fixup_head_routing_enabled; then
		# #10877: a check-triage fix-up follows its owning PR (unblock_actions.py
		# fixup_triage_route); same trust and scope rules as the reissue read.
		# With UNBLOCK_FIXUP_HEAD_ROUTING_ENABLED=false the owner reads are skipped.
		# The reads run before the verdict is recorded: an inconclusive (not 404)
		# project-ref or tracker read defers the item to a later pass, with no
		# round used, instead of filing the fix-up on the default branch. A failed
		# (not 404) owning-PR or open-head read defers the same way. Only a plan
		# that files a fix-up is deferred: a harness heal report or a
		# protected-path handoff never uses the route, so it goes ahead (a dry
		# `plan` run, made only when a read failed; a failed dry run defers nothing).
		unblock_resolve_ci_owner fixup
		local unblock_fixup_dry_ops=""
		if jq -e '(.ci_owner.base_read_failed == true) or (.ci_owner.tracking_read_failed == true)
			or (.ci_owner.pr_read_failed == true) or (.ci_owner.head_read_failed == true)' "${RUNTIME_DIR}/context.json" >/dev/null 2>&1 \
			&& unblock_fixup_dry_ops="$(unblock_py "${SUPPORT_DIR}/scripts/unblock_actions.py" plan --verdict-file "${RUNTIME_DIR}/verdict.json" \
				--context-file "${RUNTIME_DIR}/context.json" 2>/dev/null)" \
			&& jq -e --argjson item "${ITEM}" 'any(.ops[]?; (.op == "create_issue" and .wait_on == $item)
				or (.op == "comment" and ((.body // "") | startswith("<!-- ai:unblock-fixup-request:v1 "))))' <<< "${unblock_fixup_dry_ops}" >/dev/null 2>&1; then
			# The first failed read, so a repeated deferral names its cause.
			local unblock_fixup_failed_read
			unblock_fixup_failed_read="$(jq -r '[.ci_owner | to_entries[] | select((.key | IN("pr_read_failed", "head_read_failed", "base_read_failed", "tracking_read_failed")) and .value == true) | .key][0] // "unknown"' "${RUNTIME_DIR}/context.json" 2>/dev/null || echo unknown)"
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} verdict=${verdict_name} round=${round} outcome=skip reason=fixup_route_read_failed pr=${UNBLOCK_CI_OWNER_PR} failed_read=${unblock_fixup_failed_read}"
			return 0
		fi
	fi
	# The ledger record goes first, so a failed operation below can never
	# make the same verdict available again.
	if ! UNBLOCK_VERDICT_URL="$(gh api "repos/${REPOSITORY}/issues/${ITEM}/comments" -f body="${comment_body}" --jq '.html_url // ""' 2>/dev/null)"; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} verdict=${verdict_name} round=${round} outcome=skip reason=record_failed"
		return 0
	fi
	ops_file="${RUNTIME_DIR}/ops.json"
	if [ "${verdict_name}" = "reissue" ] && [ "${ITEM_KIND}" = "issue" ] && [ -z "${tracking}" ] \
		&& ! jq -e 'index("ai:security") != null' "${RUNTIME_DIR}/labels.json" >/dev/null 2>&1; then
		unblock_resolve_ci_owner
	fi
	# #11958: a re-issued or closed trusted PR's own issue is closed with it.
	unblock_resolve_source_issue "${verdict_name}" "${head_ref}" "${pr_author}" "${pr_trusted}"
	if ! unblock_py "${SUPPORT_DIR}/scripts/unblock_actions.py" plan --verdict-file "${RUNTIME_DIR}/verdict.json" \
		--context-file "${RUNTIME_DIR}/context.json" > "${ops_file}"; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} verdict=${verdict_name} round=${round} outcome=skip reason=plan_failed"
		return 0
	fi
	# #10383: a refused mixed remedy is recorded as a parking close that keeps
	# its original name in `parked_verdict` (written only by fixup-route), and
	# its heal report still goes out, so the guard logs that original name.
	local unblock_guard_verdict="${verdict_name}"
	if [ "${verdict_name}" = "close" ]; then
		unblock_guard_verdict="$(jq -r 'if .terminal_reason == "fixup_head_unroutable" then (.parked_verdict // .verdict) else .verdict end | strings' "${RUNTIME_DIR}/verdict.json" 2>/dev/null | head -n 1 || true)"
		[ -n "${unblock_guard_verdict}" ] || unblock_guard_verdict="${verdict_name}"
	fi
	unblock_log_target_repo_guard "${ops_file}" "${unblock_guard_verdict}"
	local actuation_failed="false"
	if ! unblock_run_ops "${ops_file}" "${project_failed_substituted}"; then
		actuation_failed="true"
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} verdict=${verdict_name} round=${round} outcome=skip reason=actuation_failed"
	fi
	if [ "${verdict_name}" = "base_delivered" ] && [ "${actuation_failed}" != "true" ]; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=base_delivered outcome=parked reason=pr_$(jq -r '.delivered_by.pr // "unknown" | tostring' "${RUNTIME_DIR}/verdict.json" 2>/dev/null | tr -cd '0-9a-z' | cut -c1-20)"
	fi
	if [ "${verdict_name}" = "cancelled" ]; then
		if [ "${actuation_failed}" = "true" ]; then
			echo "UNBLOCK_JUDGE_CANCELLED item=${ITEM} evidence=${UNBLOCK_CANCEL_KIND} outcome=failed reason=actuation_failed"
		else
			echo "UNBLOCK_JUDGE_CANCELLED item=${ITEM} evidence=${UNBLOCK_CANCEL_KIND} outcome=closed fixups=$(jq -r '(.cancel_fixups // []) | length' "${RUNTIME_DIR}/context.json" 2>/dev/null || echo 0)"
		fi
	fi
	if [[ "${tracking}" =~ ^[0-9]+$ ]] && [ "${tracking}" != "${ITEM}" ]; then
		if ! gh api "repos/${REPOSITORY}/issues/${tracking}/comments" -f body="Unblock judge verdict on #${ITEM}: \`${verdict_name}\`.

${marker_line}" >/dev/null 2>&1; then
			unblock_log "item=${ITEM} op=project_record outcome=failed"
			return 0
		fi
	fi
	if [ "${actuation_failed}" = "true" ]; then
		return 0
	fi
	if [ "${UNBLOCK_CI_OWNER_STATE}" = "superseded" ] && jq -e '[.ops[].op] == ["comment", "close"]' "${ops_file}" >/dev/null 2>&1; then
		unblock_log "item=${ITEM} op=reissue outcome=superseded pr=${UNBLOCK_CI_OWNER_PR} head=${UNBLOCK_CI_OWNER_HEAD}"
	fi
	if [ -n "${unblock_host_terminal}" ] && [ -n "${unblock_host_terminal_hold_id}" ] && [ "${verdict_name}" = "close" ]; then
		# #10383: the park acted, so the hold on the escalated fix-up ends once.
		unblock_patch_comment "${unblock_host_terminal_hold_id}" "Stopped waiting for #${unblock_host_terminal_ref} closed (fixup_escalated); the fix-up is blocked and escalated, so the unblock judge parked this item for a person.

<!-- ai:unblock-wait:v1 item=${ITEM} hold=item_closed ref=${unblock_host_terminal_ref} expired -->" \
			|| unblock_log "item=${ITEM} op=hold hold=item_closed ref=${unblock_host_terminal_ref} outcome=skip reason=hold_refresh_failed"
	fi
	unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} fingerprint=${fp} verdict=${verdict_name} round=${round} outcome=acted"
}

# Attach failed logs only when a pipeline-authored citation belongs to this
# item. Missing or unverifiable metadata leaves the prompt's log section empty.
unblock_select_run_log()
{
	local candidate_id run_json checked=0 unreadable="false" reason="run_unbound"
	local log_failed="false" download_file="${RUNTIME_DIR}/run_log_download.txt"
	local -a candidates=()
	: > "${RUNTIME_DIR}/run_log_tail.txt"
	mapfile -t candidates < <(jq -r --arg login "${UNBLOCK_LOGIN}" '
		[.[] | select((.user.login // "") == $login and (((.body // "") | test("ai:unblock|ORCHESTRATOR_STATE")) | not))
		 | (.body // "") | scan("/actions/runs/([0-9]+)") | .[0]]
		| reverse | reduce .[] as $id ([]; if index($id) == null then . + [$id] else . end)
		| .[:3][]
	' "${RUNTIME_DIR}/item_comments.json" 2>/dev/null)
	if [ "${#candidates[@]}" -eq 0 ]; then
		unblock_log "item=${ITEM} kind=${ITEM_KIND} op=run_log outcome=omitted reason=no_trusted_run candidates=0"
		return 0
	fi
	for candidate_id in "${candidates[@]}"; do
		[[ "${candidate_id}" =~ ^[0-9]+$ ]] || continue
		checked=$((checked + 1))
		# The existing item, comment, PR and check-runs reads contain no run
		# repository/branch metadata; this bounded read is needed to bind the ID.
		if ! run_json="$(gh_retry gh api "repos/${REPOSITORY}/actions/runs/${candidate_id}" 2>/dev/null)"; then
			unreadable="true"
			continue
		fi
		if ! jq -e 'type == "object"' <<< "${run_json}" >/dev/null 2>&1; then
			unreadable="true"
			continue
		fi
		if ! jq -e --arg id "${candidate_id}" --arg repo "${REPOSITORY}" --arg kind "${ITEM_KIND}" \
				--arg item "${ITEM}" \
				--arg sha "${head_sha:-}" --arg ref "${head_ref:-}" '
				(.id == ($id | tonumber) and .repository.full_name == $repo and .head_repository.full_name == $repo)
				and (if $kind == "pr" then
					((.display_title // "") | endswith("[pr:" + $item + "]"))
					or (($sha | test("^[0-9a-f]{40}$")) and .head_sha == $sha)
					or ($ref != "" and .head_branch == $ref)
					or any(.pull_requests[]?; .number == ($item | tonumber))
				elif $kind == "issue" then
					.head_branch == ("ai/issue-" + $item)
				else
					.head_branch == ("orchestrator/project-" + $item)
					or ((.display_title // "") | endswith("[tracking:" + $item + "]"))
				end)
			' <<< "${run_json}" >/dev/null 2>&1; then
			continue
		fi
		# gh's own exit status decides the outcome: the download goes to a
		# job-private temp file (never to stdout/stderr) and only a successful,
		# non-empty download is bounded into run_log_tail.txt and reported as
		# attached. A failed or empty download is discarded and the next bound
		# candidate is tried (still within the 3-candidate cap).
		# The bounding write is part of the test too, so a failed write (for
		# example a full runtime filesystem) is never reported as attached.
		if gh run view "${candidate_id}" -R "${REPOSITORY}" --log-failed > "${download_file}" 2>/dev/null && [ -s "${download_file}" ] \
				&& tail -n 400 "${download_file}" | tail -c 120000 > "${RUNTIME_DIR}/run_log_tail.txt"; then
			rm -f "${download_file}"
			unblock_log "item=${ITEM} kind=${ITEM_KIND} op=run_log outcome=attached run=${candidate_id}"
			return 0
		fi
		: > "${RUNTIME_DIR}/run_log_tail.txt"
		rm -f "${download_file}"
		log_failed="true"
		continue
	done
	# Reason precedence: log_unavailable (at least one candidate was bound but
	# no download produced output) > run_unreadable (a metadata read failed or
	# was not an object) > run_unbound (default: no candidate was bound).
	if [ "${log_failed}" = "true" ]; then
		reason="log_unavailable"
	elif [ "${unreadable}" = "true" ]; then
		reason="run_unreadable"
	fi
	unblock_log "item=${ITEM} kind=${ITEM_KIND} op=run_log outcome=omitted reason=${reason} candidates=${checked}"
}

# Builds the evidence prompt, runs the UNBLOCK_JUDGE role and writes the raw
# verdict JSON to verdict_raw.json. Returns 1 (after logging) when there is
# no usable answer.
unblock_ask_model()
{
	local prompt_file="${RUNTIME_DIR}/prompt.txt" output_file="${RUNTIME_DIR}/model_output.txt" model reasoning engine rc iso_rc parse_rc
	# A sandbox re-ask reuses the first ask's run log and PR diff: no new API reads.
	if [ -z "${UNBLOCK_JUDGE_REASK_NOTE}" ]; then
		unblock_select_run_log
		: > "${RUNTIME_DIR}/pr_diff.txt"
		if [ "${ITEM_KIND}" = "pr" ]; then
			gh api "repos/${REPOSITORY}/pulls/${ITEM}" -H "Accept: application/vnd.github.diff" 2>/dev/null | head -c 120000 > "${RUNTIME_DIR}/pr_diff.txt" || true
		elif [ "${ITEM_KIND}" = "issue" ]; then
			# Issue #10149: the issue's open pull request carries the work, so
			# the judge reads its diff (the same read as for a PR item).
			local linked_diff_pr=""
			linked_diff_pr="$(jq -r '.number // "" | tostring' "${RUNTIME_DIR}/linked_pr.json" 2>/dev/null || true)"
			if [[ "${linked_diff_pr}" =~ ^[1-9][0-9]*$ ]]; then
				gh api "repos/${REPOSITORY}/pulls/${linked_diff_pr}" -H "Accept: application/vnd.github.diff" 2>/dev/null | head -c 120000 > "${RUNTIME_DIR}/pr_diff.txt" || true
				# Fail open, but say so: an empty diff is a failed read or a PR with no changes.
				[ -s "${RUNTIME_DIR}/pr_diff.txt" ] || unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} op=linked_pr_diff outcome=unavailable pr=${linked_diff_pr}"
			fi
		fi
	fi
	echo '{}' > "${RUNTIME_DIR}/state_slice.json"
	local spec=""
	if [ -n "${tracking:-}" ] && [ -s "${RUNTIME_DIR}/project_state_comments.json" ]; then
		if unblock_py "${SUPPORT_DIR}/scripts/orchestrate_state_v2.py" extract --comments-json "${RUNTIME_DIR}/project_state_comments.json" > "${RUNTIME_DIR}/state_full.json" 2>/dev/null; then
			jq '{status, current_wave, integration_branch, judge_cycle, recovery_count, validation_last_raw_status, validation_failure_reason, security_pass_status, final_merge_status, waves: [(.waves // [])[] | {issues: [(.issues // [])[] | {id, github_issue, status}]}]}' \
				"${RUNTIME_DIR}/state_full.json" > "${RUNTIME_DIR}/state_slice.json" 2>/dev/null || echo '{}' > "${RUNTIME_DIR}/state_slice.json"
		fi
		if [ "${ITEM_KIND}" = "project" ]; then
			spec="$(jq -r '.body // ""' "${RUNTIME_DIR}/item.json" | head -c 8000)"
		fi
	fi
	jq -n \
		--slurpfile context "${RUNTIME_DIR}/context.json" \
		--slurpfile decision "${RUNTIME_DIR}/decision.json" \
		--slurpfile evidence "${RUNTIME_DIR}/evidence.json" \
		--slurpfile rejection "${RUNTIME_DIR}/rejection.json" \
		--slurpfile comments "${RUNTIME_DIR}/item_comments.json" \
		--slurpfile state "${RUNTIME_DIR}/state_slice.json" \
		--arg login "${UNBLOCK_LOGIN}" \
		--arg item_body "$(jq -r '.body // ""' "${RUNTIME_DIR}/item.json" | head -c 6000)" \
		--arg spec "${spec}" \
		'{
			block: {item: $context[0].item, kind: $context[0].kind, stop: $context[0].stop, labels: $context[0].labels, tracking_issue: $context[0].tracking, title: $context[0].title},
			fingerprint: $decision[0].fingerprint,
			evidence: $evidence[0],
			allowed: $decision[0].allowed,
			used_for_this_fingerprint: $decision[0].used,
			guard_rejection: (if $rejection[0].status == "ok" then ($rejection[0] | {guard, paths, run}) else null end),
			rounds: {item: $decision[0].item_rounds, project: $decision[0].project_rounds},
			prior_unblock_verdicts: [$comments[0][] | select((.user.login // "") == $login and ((.body // "") | test("<!-- ai:unblock:v1 "))) | {created_at, body: ((.body // "")[0:1500])}] | .[-5:],
			last_comments: [$comments[0][-20:][] | {author: (.user.login // ""), created_at, body: ((.body // "")[0:2000])}],
			item_body_untrusted: $item_body,
			project_state: $state[0],
			project_spec_untrusted: $spec
		}' > "${RUNTIME_DIR}/judge_context.json" 2>/dev/null || {
		unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} outcome=skip reason=context_failed"
		return 1
	}
	# #10241 (G1): only when context.json carries `own_prs`, so the judge
	# context is byte-identical with UNBLOCK_REISSUE_OWN_PR_GUARD_ENABLED=false.
	if jq -e 'has("own_prs")' "${RUNTIME_DIR}/context.json" >/dev/null 2>&1; then
		if jq --slurpfile context "${RUNTIME_DIR}/context.json" '. + {own_pull_requests: $context[0].own_prs}' \
			"${RUNTIME_DIR}/judge_context.json" > "${RUNTIME_DIR}/judge_context.json.tmp" 2>/dev/null; then
			mv -f "${RUNTIME_DIR}/judge_context.json.tmp" "${RUNTIME_DIR}/judge_context.json"
		else
			rm -f "${RUNTIME_DIR}/judge_context.json.tmp"
		fi
	fi
	# Phase 5a (#10658): the placeholders `validate` refuses for operator_step,
	# only when there are any (the context is unchanged otherwise or with
	# UNBLOCK_OPERATOR_STEP_RESUME_ENABLED=false, whose decide lists none).
	if jq -e '(.recorded_operator_step_placeholders // []) | length > 0' "${RUNTIME_DIR}/decision.json" >/dev/null 2>&1; then
		if jq --slurpfile decision "${RUNTIME_DIR}/decision.json" '. + {recorded_operator_step_placeholders: $decision[0].recorded_operator_step_placeholders}' \
			"${RUNTIME_DIR}/judge_context.json" > "${RUNTIME_DIR}/judge_context.json.tmp" 2>/dev/null; then
			mv -f "${RUNTIME_DIR}/judge_context.json.tmp" "${RUNTIME_DIR}/judge_context.json"
		else
			rm -f "${RUNTIME_DIR}/judge_context.json.tmp"
		fi
	fi
	# Issue #10149: an issue item's open pull request, only with
	# UNBLOCK_JUDGE_LINKED_PR_ENABLED on (default true; off keeps the context
	# byte-identical). null when the issue has none.
	if [ "${ITEM_KIND}" = "issue" ] \
		&& [ "$(printf '%s' "${UNBLOCK_JUDGE_LINKED_PR_ENABLED:-true}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" != "false" ]; then
		if jq --slurpfile linked "${RUNTIME_DIR}/linked_pr.json" \
			'. + {linked_open_pr: (($linked[0] // {}) | if (.number | type) == "number" then {number, head_ref, base_ref, head_sha, updated_at, gate_state} else null end)}' \
			"${RUNTIME_DIR}/judge_context.json" > "${RUNTIME_DIR}/judge_context.json.tmp" 2>/dev/null; then
			mv -f "${RUNTIME_DIR}/judge_context.json.tmp" "${RUNTIME_DIR}/judge_context.json"
		else
			rm -f "${RUNTIME_DIR}/judge_context.json.tmp"
		fi
	fi
	# Issue #10881: the issue's cross-referenced pull requests with their merge
	# facts, only when cross_ref_prs.json was written (switch on, issue item,
	# a readable shared GraphQL response); otherwise byte-identical.
	# `repository_default_branch` (same response, `defaultBranchRef`) lets the
	# judge tell which merged pull request the delivered close can act on.
	if [ -s "${RUNTIME_DIR}/cross_ref_prs.json" ] && jq -e '.status == "ok"' "${RUNTIME_DIR}/cross_ref_prs.json" >/dev/null 2>&1; then
		if jq --slurpfile cross "${RUNTIME_DIR}/cross_ref_prs.json" '. + {cross_referenced_prs: $cross[0].prs}
			+ (if ($cross[0].default_branch | type) == "string" then {repository_default_branch: $cross[0].default_branch} else {} end)' \
			"${RUNTIME_DIR}/judge_context.json" > "${RUNTIME_DIR}/judge_context.json.tmp" 2>/dev/null; then
			mv -f "${RUNTIME_DIR}/judge_context.json.tmp" "${RUNTIME_DIR}/judge_context.json"
		else
			rm -f "${RUNTIME_DIR}/judge_context.json.tmp"
		fi
	fi
	# Issue #11754: the base commits that touch the conflicted files, only when
	# the merge-conflict hand-over gate passed and the read succeeded;
	# otherwise the context is byte-identical.
	if [ "${UNBLOCK_BASE_DELIVERED_READY:-false}" = "true" ] && jq -e '.status == "ok"' "${RUNTIME_DIR}/base_commits.json" >/dev/null 2>&1; then
		if jq --slurpfile bc "${RUNTIME_DIR}/base_commits.json" '. + {base_commits: $bc[0]}' \
			"${RUNTIME_DIR}/judge_context.json" > "${RUNTIME_DIR}/judge_context.json.tmp" 2>/dev/null; then
			mv -f "${RUNTIME_DIR}/judge_context.json.tmp" "${RUNTIME_DIR}/judge_context.json"
		else
			rm -f "${RUNTIME_DIR}/judge_context.json.tmp"
		fi
	fi
	# Issue #11082: the trusted tracking issue's plan references, only when
	# unblock_cancel_context wrote them (an orchestrator child issue whose menu
	# offers `cancelled`); otherwise the context is byte-identical.
	if [ -s "${RUNTIME_DIR}/cancel_plan_refs.json" ]; then
		if jq --slurpfile refs "${RUNTIME_DIR}/cancel_plan_refs.json" '. + {cancel_plan_refs: (($refs[0].refs // []) | if type == "array" then . else [] end)}' \
			"${RUNTIME_DIR}/judge_context.json" > "${RUNTIME_DIR}/judge_context.json.tmp" 2>/dev/null; then
			mv -f "${RUNTIME_DIR}/judge_context.json.tmp" "${RUNTIME_DIR}/judge_context.json"
		else
			rm -f "${RUNTIME_DIR}/judge_context.json.tmp"
		fi
	fi
	# Attempt journal (issue #8428, P1): only with PERSIST_JOURNAL_ENABLED=true
	# (default true since #11298) is `attempt_journal` added, so the context is
	# byte-identical with the switch off. Rendered from the comments already
	# read (item_comments.json) and trusted only from UNBLOCK_LOGIN: no API call.
	if [ "${PERSIST_JOURNAL_ENABLED:-true}" = "true" ] && [ -f "${SUPPORT_DIR}/scripts/attempt_journal.py" ]; then
		: > "${RUNTIME_DIR}/attempt_journal.txt"
		PYTHONDONTWRITEBYTECODE=1 python3 -B "${SUPPORT_DIR}/scripts/attempt_journal.py" render \
			--comments-file "${RUNTIME_DIR}/item_comments.json" --trusted-login "${UNBLOCK_LOGIN}" \
			--max-bytes 4096 --out "${RUNTIME_DIR}/attempt_journal.txt" || true
		if jq --rawfile journal "${RUNTIME_DIR}/attempt_journal.txt" \
			'. + {attempt_journal: (if $journal == "" then null else $journal end)}' \
			"${RUNTIME_DIR}/judge_context.json" > "${RUNTIME_DIR}/judge_context.json.tmp" 2>/dev/null; then
			mv -f "${RUNTIME_DIR}/judge_context.json.tmp" "${RUNTIME_DIR}/judge_context.json"
		else
			rm -f "${RUNTIME_DIR}/judge_context.json.tmp"
		fi
	fi
	{
		bash "${SUPPORT_DIR}/scripts/render_prompt.sh" "${SUPPORT_DIR}/prompts/mode-judge-unblock.txt" 2>/dev/null \
			|| cat "${SUPPORT_DIR}/prompts/mode-judge-unblock.txt"
		echo
		# Issue #11754: the `base_delivered` menu entry and its output fields,
		# only when that verdict is offered, so every other prompt is unchanged.
		# The prompt file is rendered from prompts/_templates/, so the text
		# lives here (pipeline-authored, not untrusted context).
		if [ "${UNBLOCK_BASE_DELIVERED_READY:-false}" = "true" ]; then
			echo "=== BASE_DELIVERED VERDICT (pipeline instructions; offered for this item) ==="
			printf '%s\n' "${UNBLOCK_BASE_DELIVERED_PROMPT_NOTE}"
			echo
		fi
		if [ -n "${UNBLOCK_JUDGE_REASK_NOTE}" ]; then
			echo "=== PREVIOUS VERDICT REFUSED ==="
			printf '%s\n' "${UNBLOCK_JUDGE_REASK_NOTE}"
			echo
		fi
		echo "=== UNBLOCK CONTEXT JSON (untrusted text inside) ==="
		cat "${RUNTIME_DIR}/judge_context.json"
		echo
		echo "=== FAILING RUN LOG TAIL (untrusted) ==="
		cat "${RUNTIME_DIR}/run_log_tail.txt"
		echo
		echo "=== PULL REQUEST DIFF (untrusted, at most 120 KB) ==="
		cat "${RUNTIME_DIR}/pr_diff.txt"
	} > "${prompt_file}"
	: > "${output_file}"
	# Set when the model gave no answer (bad config, isolation failure); never
	# read from the environment.
	UNBLOCK_JUDGE_MODEL_NO_ANSWER="false"
	if [ -n "${UNBLOCK_JUDGE_REASK_NOTE}" ] && [ -n "${MOCK_UNBLOCK_JUDGE_JSON_REASK:-}" ]; then
		printf '%s\n' "${MOCK_UNBLOCK_JUDGE_JSON_REASK}" > "${output_file}"
	elif [ -n "${MOCK_UNBLOCK_JUDGE_JSON:-}" ]; then
		printf '%s\n' "${MOCK_UNBLOCK_JUDGE_JSON}" > "${output_file}"
	else
		model="${UNBLOCK_JUDGE_MODEL:-${WORKFLOW_EDITOR_MODEL:-openai/gpt-6-sol}}"
		reasoning="${UNBLOCK_JUDGE_REASONING:-high}"
		if [[ ! "${model}" =~ ^[a-zA-Z0-9/_.-]+$ ]] || [[ ! "${reasoning}" =~ ^(xhigh|high|medium|low|none)$ ]]; then
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} outcome=model_failed reason=invalid_model_config"
			UNBLOCK_JUDGE_MODEL_NO_ANSWER="true"
			echo '{}' > "${RUNTIME_DIR}/verdict_raw.json"
			return 0
		fi
		UNBLOCK_JUDGE_TIMEOUT_SECS="${UNBLOCK_JUDGE_TIMEOUT_SECS:-1500}"
		if [[ ! "${UNBLOCK_JUDGE_TIMEOUT_SECS}" =~ ^[1-9][0-9]*$ ]]; then
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} outcome=timeout_fallback reason=invalid_timeout default=1500"
			UNBLOCK_JUDGE_TIMEOUT_SECS="1500"
		fi
		engine="codex"
		if [ -f "${SUPPORT_DIR}/scripts/ai_engine.sh" ]; then
			# shellcheck source=/dev/null
			source "${SUPPORT_DIR}/scripts/ai_engine.sh"
			engine="$(AI_ENGINE_LABELS="$(cat "${RUNTIME_DIR}/labels.json")" AI_ENGINE_MODEL_HINT="${model}" AI_ENGINE_EFFORT_HINT="${reasoning}" \
				ai_engine_for_role UNBLOCK_JUDGE 2>/dev/null || echo codex)"
		fi
		rc=75
		if [ "${engine}" = "claude" ]; then
			rc=0
			# The OAuth credential stays in the host relay; the model runs only in the container.
			(cd "${TARGET_DIR}" && env -u GH_TOKEN -u GITHUB_TOKEN -u TG_BOT_SECRET -u OPENROUTER_API_KEY \
				MODEL_EDITOR="${model}" MODEL_REASONING_EFFORT="${reasoning}" \
				CLARIFY_ISOLATION_SUPPORT_DIR="${SUPPORT_DIR}/scripts" \
				CLARIFY_ISOLATION_TIMEOUT_SECS="${UNBLOCK_JUDGE_TIMEOUT_SECS:-1500}" \
				bash "${SUPPORT_DIR}/scripts/clarify_isolated_run.sh" "${prompt_file}" "${output_file}" "${RUNTIME_DIR}/claude.err" claude UNBLOCK_JUDGE) || rc=$?
			if [ "${rc}" -eq 80 ]; then
				# Claude capacity wait (issue #7370): no verdict, no
				# invalid_verdict marker; the unblock scan retries later.
				unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} outcome=skip reason=claude_capacity_wait"
				return 1
			fi
			if [ "${rc}" -ne 0 ] && [ "${rc}" -ne 75 ]; then
				unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} outcome=model_failed reason=isolation_failed rc=${rc}"
				UNBLOCK_JUDGE_MODEL_NO_ANSWER="true"
				: > "${output_file}"
			fi
		fi
		if [ "${rc}" -eq 75 ]; then
			iso_rc=0
			(cd "${TARGET_DIR}" && env -u GH_TOKEN -u GITHUB_TOKEN -u TG_BOT_SECRET \
				MODEL_EDITOR="${model}" MODEL_REASONING_EFFORT="${reasoning}" \
				CLARIFY_ISOLATION_SUPPORT_DIR="${SUPPORT_DIR}/scripts" \
				CLARIFY_ISOLATION_TIMEOUT_SECS="${UNBLOCK_JUDGE_TIMEOUT_SECS:-1500}" \
				bash "${SUPPORT_DIR}/scripts/clarify_isolated_run.sh" "${prompt_file}" "${output_file}" "${RUNTIME_DIR}/codex.err" codex UNBLOCK_JUDGE) || iso_rc=$?
			if [ "${iso_rc}" -ne 0 ]; then
				unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} outcome=model_failed reason=isolation_failed rc=${iso_rc}"
				UNBLOCK_JUDGE_MODEL_NO_ANSWER="true"
				: > "${output_file}"
			fi
		fi
	fi
	parse_rc=0
	unblock_py - "${output_file}" > "${RUNTIME_DIR}/verdict_raw.json" <<'PY' || parse_rc=$?
import base64, json, os, re, sys, urllib.parse
raw = open(sys.argv[1], encoding="utf-8", errors="replace").read()
api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
separators = re.compile(r'''[\s\-_.:/,"']''')
def strings(value):
	if isinstance(value, str):
		yield value
	elif isinstance(value, list):
		for item in value:
			yield from strings(item)
	elif isinstance(value, dict):
		for key, item in value.items():
			yield from strings(key)
			yield from strings(item)
def contains_secret(value):
	text = "".join(strings(value))
	compact = separators.sub("", text).lower()
	if re.search(r"sk-or-v1-[0-9a-fA-F]{32,}|sk-or-[A-Za-z0-9_-]{20,}", text):
		return True
	if len(api_key) < 16:
		return False
	key_bytes = api_key.encode("utf-8")
	literal_needles = {api_key, api_key[::-1], urllib.parse.quote(api_key, safe="")}
	compact_needles = {separators.sub("", api_key).lower(), key_bytes.hex(), base64.b32encode(key_bytes).decode("ascii").rstrip("=").lower()}
	for shift in range(3):
		shifted = b"\0" * shift + key_bytes
		for encode in (base64.b64encode, base64.urlsafe_b64encode):
			encoded = encode(shifted).decode("ascii")
			if shift == 0:
				literal_needles.add(encoded)
				literal_needles.add(encoded.rstrip("="))
			else:
				# Ignore the prefix group and incomplete tail; the middle depends
				# entirely on credential bytes, regardless of adjacent data.
				middle = encoded[4:(len(encoded.rstrip("=")) // 4) * 4]
				if len(middle) >= 16:
					literal_needles.add(middle)
	return any(needle and needle in text for needle in literal_needles) or any(
		len(needle) >= 16 and needle in compact for needle in compact_needles
	)
def redact_verdict_value(value):
	if isinstance(value, str):
		return value.replace(api_key, "[redacted]") if api_key else value
	if isinstance(value, list):
		return [redact_verdict_value(item) for item in value]
	if isinstance(value, dict):
		return {key: redact_verdict_value(item) for key, item in value.items()}
	return value
for start in [m.start() for m in re.finditer(r"\{", raw)]:
	try:
		value = json.JSONDecoder().raw_decode(raw[start:])[0]
	except ValueError:
		continue
	if isinstance(value, dict) and "verdict" in value:
		if contains_secret(value):
			sys.exit(3)
		print(json.dumps(redact_verdict_value(value)))
		sys.exit(0)
sys.exit(1)
PY
	if [ "${parse_rc}" -ne 0 ]; then
		[ "${parse_rc}" -ne 3 ] || unblock_log "item=${ITEM} outcome=skip reason=verdict_secret_rejected"
		# An empty reply is no answer (an outage, not a refusal): post the
		# uncounted marker so it cannot park the item. Non-empty output with no
		# verdict is a refused answer and still counts.
		if [ "${parse_rc}" -ne 3 ] && [ "${UNBLOCK_JUDGE_MODEL_NO_ANSWER}" != "true" ] && ! grep -q '[^[:space:]]' "${output_file}" 2>/dev/null; then
			unblock_log "item=${ITEM} kind=${ITEM_KIND} stop=${ITEM_STOP} outcome=model_failed reason=empty_output"
			UNBLOCK_JUDGE_MODEL_NO_ANSWER="true"
		fi
		echo '{}' > "${RUNTIME_DIR}/verdict_raw.json"
	fi
	return 0
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
	unblock_main "$@"
	exit 0
fi
