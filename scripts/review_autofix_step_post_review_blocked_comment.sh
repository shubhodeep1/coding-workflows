#!/usr/bin/env bash
# Body of the "Post review-blocked comment on PR (autofix exhaustion)" step in
# .github/workflows/review_autofix.yml, moved out of the workflow to keep it
# under GitHub's 512,000-byte workflow file limit (a larger file never
# starts runs). The step sources this file in its own shell, so the step's
# if:, env: and continue-on-error: stay in the workflow; edit those there.
# GitHub does not substitute workflow expressions in a sourced script, so the
# step passes github.server_url, github.repository and github.run_id in as
# AUTOFIX_STEP_SERVER_URL, AUTOFIX_STEP_REPOSITORY and AUTOFIX_STEP_RUN_ID;
# they default to the runner's GITHUB_* values when unset.
set -euo pipefail
AUTOFIX_STEP_SERVER_URL="${AUTOFIX_STEP_SERVER_URL:-${GITHUB_SERVER_URL:-https://github.com}}"
AUTOFIX_STEP_REPOSITORY="${AUTOFIX_STEP_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
AUTOFIX_STEP_RUN_ID="${AUTOFIX_STEP_RUN_ID:-${GITHUB_RUN_ID:-}}"
source "${SUPPORT_SCRIPTS_DIR}/gh_helpers.sh" 2>/dev/null || true

RUN_URL="${AUTOFIX_STEP_SERVER_URL}/${AUTOFIX_STEP_REPOSITORY}/actions/runs/${AUTOFIX_STEP_RUN_ID}"

# Reason-specific body. The generic "max autofix iterations"
# body posted unconditionally (pre-fix) confused operators
# when the actual refusal was a transient gate — e.g. the
# merge_with_followup self-deadlock observed on tele-funtoken-
# msg-scoring PR #2989, where the judge approved the merge but
# the check-runs gate refused it because the rb_judge's own
# host job (review / codex-agent) was still in_progress.
# judge_skip_reason now carries the proximate cause from
# scripts/review_rb_judge.sh so the comment can explain what
# actually happened. Empty reason = legacy / pre-fix script,
# falls through to the original body.
AUTOFIX_CAP_HEAD_LATCH="false"
# Issue #12260: a case that needs no manual work sets this to false to leave
# out the "What to do" list below. Script-local; every other reason keeps it.
RB_BLOCKED_SHOW_ACTION_LIST="true"
case "${JUDGE_SKIP_REASON:-}" in
  isolation_unavailable)
    BODY_HEADING="AI review/autofix — judge deferred: isolation unavailable"
    BODY_DETAIL="The judge could not prepare its credential-free sandbox (for example, the PR snapshot exceeded the isolation size limit or support files are missing). It refused to run a host writer on PR content. Linked issues remain labelled \`ai:review-blocked\`; stall recovery will retry the judge. If this repeats on the same head, a human must review."
    ;;
  missing_followup_details)
    BODY_HEADING="AI review/autofix — judge omitted follow-up issue details"
    BODY_DETAIL="The review-blocked judge chose \`merge_with_followup\` but returned an empty \`followup_issue.title\` and/or \`.body\`, so the workflow refused the action rather than merge code without durable tracking for the deferred gap. Stall recovery will re-fire the judge; if this repeats, inspect the judge output in the workflow log."
    ;;
  blocking_check_runs)
    # Issue #10137/#10368: the judge sets judge_blocking_checks_settled=true
    # when nothing was pending, so the blocking checks already finished
    # without success. Both env vars default to empty, so an older workflow
    # copy keeps the in-flight text below.
    if [ "${JUDGE_BLOCKING_CHECKS_SETTLED:-}" = "true" ]; then
      # The names come from check-runs a PR head can define: drop backticks,
      # CR/LF and other control characters before embedding them.
      RB_SETTLED_CHECK_NAMES="$(printf '%s' "${JUDGE_BLOCKING_CHECK_NAMES:-}" | LC_ALL=C tr -d '`\000-\037\177' | cut -c1-500 | tr -d '\n')"
      if [ -n "${RB_SETTLED_CHECK_NAMES}" ]; then
        RB_SETTLED_CHECK_LIST="\`${RB_SETTLED_CHECK_NAMES}\`"
      else
        RB_SETTLED_CHECK_LIST="the check names could not be read; see the PR's checks"
      fi
      BODY_HEADING="AI review/autofix — merge gated by failed required check-runs"
      BODY_DETAIL="The review-blocked judge approved this PR, but these required check-runs on the head commit have already finished without success and will not turn green by waiting: ${RB_SETTLED_CHECK_LIST}. Only when every one of them was cancelled or timed out does the judge request an automatic rerun, at most once per head and run id; otherwise push a fix or rerun the check. Linked issues remain labelled \`ai:review-blocked\`."
    else
      BODY_HEADING="AI review/autofix — merge gated by in-flight check-runs"
      BODY_DETAIL="The review-blocked judge approved this PR but other CI check-runs on the head commit had not yet completed when the merge was attempted. Stall recovery will re-fire the judge after the remaining check-runs settle; no action is required unless the blocking checks themselves are stuck. Linked issues remain labelled \`ai:review-blocked\` so the recovery ladder will retry."
    fi
    ;;
  check_runs_query_failed)
    BODY_HEADING="AI review/autofix — judge could not query check-runs"
    BODY_DETAIL="The review-blocked judge could not fetch the check-runs API for the PR head commit and refused the merge rather than land code against unvalidated CI state. This is usually transient; stall recovery will re-fire the judge. If it persists, check the workflow run log for the GitHub API error."
    ;;
  unresolved_head_sha)
    BODY_HEADING="AI review/autofix — judge could not resolve PR head SHA"
    BODY_DETAIL="The review-blocked judge could not resolve the PR head SHA from the GitHub PR JSON and refused the merge to avoid landing unjudged code. Stall recovery will re-fire the judge. If this recurs, the GitHub PR API may be returning a partial payload — check the workflow run log."
    ;;
  stale_head)
    BODY_HEADING="AI review/autofix — PR head moved during the judge call"
    BODY_DETAIL="A commit was pushed to this PR while the review-blocked judge was running, so the judge took no action on the head it had not evaluated. The push starts a new review run; stall recovery re-fires the judge if the PR stays blocked. No action is required."
    ;;
  head_unverified)
    BODY_HEADING="AI review/autofix — judge could not read the PR head"
    BODY_DETAIL="The review-blocked judge could not read the live PR head SHA and refused its fix or close-and-reissue action rather than act on an unverified head. This is usually transient; stall recovery will re-fire the judge."
    ;;
  comments_context_incomplete)
    BODY_HEADING="AI review/autofix — judge deferred: PR comments could not be fully read"
    BODY_DETAIL="The review-blocked judge could not fully read this PR's comments (an API read failed), so it withheld every merge-enabling outcome rather than act on context that may be missing review findings. This is usually transient; the next judge cycle decides again. No action is required unless this repeats."
    ;;
  sync_merge_failed)
    BODY_HEADING="AI review/autofix — judge approved merge but \`gh pr merge\` failed"
    BODY_DETAIL="The review-blocked judge approved this PR and all check-runs had settled, but the synchronous \`gh pr merge\` call failed (\`--squash\`, or \`--merge\` for \`auto/forward-merge-stable-*\` PRs, which must keep a merge commit). Typical causes: branch-protection rules, a merge queue requirement, missing permissions on the GH token, GitHub returning 422, or a concurrent push that changed HEAD. Stall recovery will re-fire the judge; the operator may need to merge manually if the underlying cause is permission/policy."
    ;;
  auto_merge_disabled)
    BODY_HEADING="AI review/autofix — judge approved merge but auto-merge is disabled"
    BODY_DETAIL="The review-blocked judge approved this PR but \`ENABLE_AUTO_MERGE\` is false in repo configuration, so the judge cannot land the merge itself. Please merge this PR manually; the follow-up tracking issue will be created on the next judge run after the merge lands."
    ;;
  merge_conflict)
    BODY_HEADING="AI review/autofix — PR has merge conflicts"
    BODY_DETAIL="The review-blocked judge could not act because the PR has merge conflicts against its base branch (mergeable=false). Please resolve the conflicts (rebase or merge the base branch) and push; the autofix loop will re-run."
    ;;
  mergeability_pending)
    # Issue #12886: review_rb_judge.sh exports the sync merge guard's state
    # and blockers through GITHUB_ENV. When GitHub reported the PR blocked
    # with known blockers (e.g. `ci/final (missing)`), name them; otherwise
    # (unset, unknown, or a different state) keep the original text.
    RB_SYNC_BLOCKER_NAMES="$(printf '%s' "${RB_JUDGE_SYNC_MERGE_BLOCKERS:-}" | LC_ALL=C tr -d '`\000-\037\177' | cut -c1-300 | tr -d '\n')"
    if [ "${RB_JUDGE_SYNC_MERGE_STATE:-}" = "blocked" ] && [ -n "${RB_SYNC_BLOCKER_NAMES}" ] \
      && [ "${RB_SYNC_BLOCKER_NAMES}" != "unknown" ] && [ "${RB_SYNC_BLOCKER_NAMES}" != "none" ]; then
      BODY_HEADING="AI review/autofix — waiting for ${RB_SYNC_BLOCKER_NAMES}"
      BODY_DETAIL="GitHub reports this PR blocked until these required checks pass: \`${RB_SYNC_BLOCKER_NAMES}\`. The merge was deferred. When a status is missing, the final CI run is started or already running for this head, and the merge retries once the checks pass. No action is required unless the checks fail."
    else
      BODY_HEADING="AI review/autofix — mergeability still computing"
      BODY_DETAIL="The review-blocked judge could not act because GitHub was still computing the PR's mergeability state when the gate ran. Stall recovery will re-fire the judge shortly; no action is required unless the state remains unknown for an extended period."
    fi
    ;;
  base_freshness_unknown)
    # review_rb_judge.sh: the merge-base freshness gate could not verify the
    # base (merge lease held by another PR, or the freshness check failed).
    # Not autofix exhaustion; the judge re-fires and merges once it can.
    # Lease guidance only when review_rb_judge.sh exported a lease blocker
    # (merge_lease_* reasons); other reasons (compare_failed, ...) have no lease.
    RB_LEASE_HOLDER_TEXT=" The judge re-fires and retries the merge; if this persists, check the run log for the freshness reason."
    [[ ! "${JUDGE_MERGE_LEASE_BLOCKER:-}" =~ ^[0-9]+$ ]] || RB_LEASE_HOLDER_TEXT=" The merge lease is held by or queued for PR #${JUDGE_MERGE_LEASE_BLOCKER}; the merge retries when the lease frees. If this persists, check that PR."
    BODY_HEADING="AI review/autofix — merge deferred: base freshness could not be verified"
    BODY_DETAIL="The review-blocked judge approved \`merge_with_followup\`, but the merge-base freshness gate could not verify this PR's base (the merge lease is held by another PR, or the freshness check failed), so the merge was deferred and no branch update was requested. This is not autofix exhaustion.${RB_LEASE_HOLDER_TEXT} Linked issues remain labelled \`ai:review-blocked\`."
    ;;
  base_moved_overlap)
    # Issue #12260 (seen on PR #12167): review_rb_judge.sh approved
    # merge_with_followup, then updated the branch because the base changed
    # files this PR also changes. The new head is reviewed and merged after
    # its CI passes, so no one has to act: no "What to do" list and no
    # autofix-cap head marker (AUTOFIX_CAP_HEAD_LATCH stays false). No
    # dedupe marker either: each overlap update moves the head.
    BODY_HEADING="AI review/autofix — merge deferred: branch updated from the base"
    BODY_DETAIL="The review-blocked judge approved \`merge_with_followup\`, but the base branch had changed files that this PR also changes, so the branch was updated from the base instead of merging. The PR merges after CI passes on the new head. This is not autofix exhaustion, and no action is required. Linked issues remain labelled \`ai:review-blocked\` until the merge."
    RB_BLOCKED_SHOW_ACTION_LIST="false"
    ;;
  fix_no_changes|fix_no_changes_exhausted)
    # Issue #10738: the judge decided `fix`, but its fix pass (and the in-run
    # retry) changed no file while blocking items remain, so the judge set the
    # head gate to failure instead of approving the head.
    BODY_HEADING="AI review/autofix — judge fix produced no changes"
    if [ "${JUDGE_SKIP_REASON}" = "fix_no_changes_exhausted" ]; then
      BODY_DETAIL="The review-blocked judge decided \`fix\` because blocking issues remain, but its fix pass changed no file, and the review-blocked retry budget is used up. The \`ai-review/head-gate\` status is failing (\"judge fix produced no changes\"). The PR is labelled \`ai:needs-human\`, so the unblock judge takes over (fix-up issue route). Linked issues remain labelled \`ai:review-blocked\`."
    else
      BODY_DETAIL="The review-blocked judge decided \`fix\` because blocking issues remain, but its fix pass changed no file, even on a retry with the blocking issues as the explicit target. The \`ai-review/head-gate\` status is failing (\"judge fix produced no changes\") instead of approving this head. Stall recovery re-runs the judge for another round, which counts against the review-blocked retry budget. Linked issues remain labelled \`ai:review-blocked\`."
    fi
    ;;
  followup_issue_create_failed)
    BODY_HEADING="AI review/autofix — merge landed but follow-up issue creation failed"
    BODY_DETAIL="The review-blocked judge approved \`merge_with_followup\` and the PR merge succeeded, but GitHub failed while creating the follow-up issue. The deferred gap is not yet tracked; please create the follow-up manually if needed, or let stall recovery / a subsequent judge run retry issue creation."
    ;;
  *)
    BODY_HEADING="AI review/autofix blocked — needs human intervention"
    BODY_DETAIL="This PR has reached the maximum number of autofix iterations (${MAX_AUTOFIX_ITERATIONS}) without resolving all review issues. The remaining problems could not be auto-fixed and require manual attention."
    AUTOFIX_CAP_HEAD_LATCH="true"
    ;;
esac

# The "What to do" block carries its own trailing blank line, so every
# reason that keeps it produces the same bytes as before issue #12260.
RB_BLOCKED_ACTION_LIST_BLOCK=""
if [ "${RB_BLOCKED_SHOW_ACTION_LIST}" = "true" ]; then
  RB_BLOCKED_ACTION_LIST_BLOCK="$(cat <<'EOF'
**What to do:**
- Review the editor summary comments above for details on what was fixed and what was not
- Address the remaining issues manually if needed
- Push a new commit to re-trigger the review workflow if you have made changes
EOF
)"$'\n\n'
fi

BODY="$(cat <<EOF
**${BODY_HEADING}**

${BODY_DETAIL}

${RB_BLOCKED_ACTION_LIST_BLOCK}Linked issues have been labeled \`ai:review-blocked\`.

Run: ${RUN_URL}
EOF
)"

# Issue #9917: the default (autofix-cap) comment is a latch bound to the head
# it fired on. The marker names that head, so the poller's
# release_head_bound_needs_human_latches (scripts/orchestrate_poll_process.sh)
# can remove ai:needs-human once the PR moves to another head. The blocked
# comment only fires when no autofix push happened in this run, so the gate
# head is the PR's current head. A missing or malformed head writes no marker
# (the poller then falls back to the run URL above). It goes before the
# rb-judge-crash marker below, which must stay last for its dedupe.
if [ "${AUTOFIX_CAP_HEAD_LATCH:-false}" = "true" ] && [[ "${AUTOFIX_FAILURE_HEAD_SHA:-}" =~ ^[0-9a-f]{40}$ ]]; then
	BODY+=$'\n\n'"<!-- ai:autofix-cap-head:v1 head=${AUTOFIX_FAILURE_HEAD_SHA} -->"
fi

# Issue #9249: a judge crash (RB_JUDGE_STATUS=failed) or a failed model
# call (llm_failed* / json_parse_failed*) before autofix ran out is not
# autofix exhaustion. The condition matches the "Telegram review-blocked
# judge decision" step in review_autofix.yml. For such a crash the comment
# carries a per-head marker; when a comment by the token's own identity
# already has the same marker, the duplicate POST is skipped and
# rb_judge_crash_repeat=true tells the alert step to log only. Every read
# or parse failure fails open: the comment is posted and repeat=false.
# A provider outage (RB_JUDGE_PROVIDER_UNAVAILABLE=true, issue #6633) is
# not a crash: the alert step skips it, so it must leave no marker that
# would later suppress the first alert for a real crash on this head.
RB_JUDGE_CRASH_REASON=""
RB_JUDGE_CRASH_REPEAT="false"
if [ "${RB_JUDGE_PROVIDER_UNAVAILABLE:-}" != "true" ] && [[ "${AUTOFIX_ITERATION:-}" =~ ^[0-9]+$ ]] && [[ "${MAX_AUTOFIX_ITERATIONS:-}" =~ ^[0-9]+$ ]] && [ "${AUTOFIX_ITERATION}" -lt "${MAX_AUTOFIX_ITERATIONS}" ]; then
	if [ "${RB_JUDGE_STATUS:-}" = "failed" ]; then
		RB_JUDGE_CRASH_REASON="judge_crashed"
	elif [[ "${JUDGE_SKIP_REASON:-}" == llm_failed* || "${JUDGE_SKIP_REASON:-}" == json_parse_failed* ]]; then
		RB_JUDGE_CRASH_REASON="unknown"
		[[ ! "${JUDGE_SKIP_REASON}" =~ ^[a-z0-9_]+$ ]] || RB_JUDGE_CRASH_REASON="${JUDGE_SKIP_REASON}"
	fi
fi
# A merge_with_followup deferred because base freshness could not be
# verified (judge_skip_reason=base_freshness_unknown, e.g. a held merge
# lease) re-fires the judge until the lease frees. It uses the same per-head
# dedupe with its own marker (head only, so a changed freshness detail on
# the same head does not re-post), and rb_judge_freshness_repeat=true tells
# the alert step to log only. Same fail-open rules as the crash marker.
RB_JUDGE_FRESHNESS_REPEAT="false"
RB_BLOCKED_DEDUPE_MARKER=""
RB_BLOCKED_DEDUPE_TAG=""
RB_BLOCKED_DEDUPE_REPEAT="false"
if [[ "${AUTOFIX_FAILURE_HEAD_SHA:-}" =~ ^[0-9a-f]{40}$ ]]; then
	if [ -n "${RB_JUDGE_CRASH_REASON}" ]; then
		RB_JUDGE_CRASH_MARKER="<!-- rb-judge-crash:v1 head=${AUTOFIX_FAILURE_HEAD_SHA} reason=${RB_JUDGE_CRASH_REASON} -->"
		RB_BLOCKED_DEDUPE_MARKER="${RB_JUDGE_CRASH_MARKER}"
		RB_BLOCKED_DEDUPE_TAG="rb-judge-crash"
	elif [ "${RB_JUDGE_PROVIDER_UNAVAILABLE:-}" != "true" ] && [ "${JUDGE_SKIP_REASON:-}" = "base_freshness_unknown" ]; then
		RB_BLOCKED_DEDUPE_MARKER="<!-- rb-judge-base-freshness:v1 head=${AUTOFIX_FAILURE_HEAD_SHA} -->"
		RB_BLOCKED_DEDUPE_TAG="rb-judge-base-freshness"
	fi
fi
if [ -n "${RB_BLOCKED_DEDUPE_MARKER}" ]; then
	BODY+=$'\n\n'"${RB_BLOCKED_DEDUPE_MARKER}"
	# Only a body that ends with the marker on its own line (as this step
	# writes it: last, after a line break, trailing whitespace ignored)
	# counts, so a trusted comment that merely quotes the marker, even as
	# its final text, cannot suppress the alert.
	# API audit (§14): this step has no comment snapshot (the gate job's is
	# in another job), so the newest page is read through tg_helpers.sh,
	# only on judge-crash and base-freshness-deferral runs.
	if [ -f "${SUPPORT_SCRIPTS_DIR:-}/tg_helpers.sh" ] && source "${SUPPORT_SCRIPTS_DIR}/tg_helpers.sh" \
		&& type _tg_newest_comments_json >/dev/null 2>&1 && type _tg_tracking_author_login >/dev/null 2>&1; then
		_tg_tracking_author_login
		rb_judge_crash_login="${_TG_TRACKING_AUTHOR_CURRENT:-github-actions[bot]}"
		# Read the same repository the POST below writes to.
		if rb_judge_crash_comments="$(GITHUB_REPOSITORY="${AUTOFIX_STEP_REPOSITORY:-${GITHUB_REPOSITORY:-}}" _tg_newest_comments_json "${PR_NUMBER}")"; then
			rb_judge_crash_count="$(printf '%s' "${rb_judge_crash_comments}" | jq -r --arg login "${rb_judge_crash_login}" --arg marker "${RB_BLOCKED_DEDUPE_MARKER}" \
				"${_TG_TRACKING_JQ_DEFS}"'[.[]? | select(tg_trusted($login) and (.body | sub("\\s+\\z"; "") | endswith("\n" + $marker)))] | length' 2>/dev/null)" || rb_judge_crash_count=""
			if [[ "${rb_judge_crash_count}" =~ ^[0-9]+$ ]]; then
				[ "${rb_judge_crash_count}" -lt 1 ] || RB_BLOCKED_DEDUPE_REPEAT="true"
			else
				echo "::warning::${RB_BLOCKED_DEDUPE_TAG} dedupe could not parse the comments of PR #${PR_NUMBER}; posting"
			fi
		else
			echo "::warning::${RB_BLOCKED_DEDUPE_TAG} dedupe read failed for PR #${PR_NUMBER}; posting"
		fi
	else
		echo "::warning::${RB_BLOCKED_DEDUPE_TAG} dedupe unavailable (tg_helpers.sh missing from the support bundle, failed to load, or lacks the comment helpers) for PR #${PR_NUMBER}; posting"
	fi
fi
if [ "${RB_BLOCKED_DEDUPE_TAG}" = "rb-judge-crash" ]; then
	RB_JUDGE_CRASH_REPEAT="${RB_BLOCKED_DEDUPE_REPEAT}"
elif [ "${RB_BLOCKED_DEDUPE_TAG}" = "rb-judge-base-freshness" ]; then
	RB_JUDGE_FRESHNESS_REPEAT="${RB_BLOCKED_DEDUPE_REPEAT}"
fi
echo "rb_judge_crash_repeat=${RB_JUDGE_CRASH_REPEAT}" >> "${GITHUB_OUTPUT:-/dev/null}"
echo "rb_judge_freshness_repeat=${RB_JUDGE_FRESHNESS_REPEAT}" >> "${GITHUB_OUTPUT:-/dev/null}"

if [ "${RB_JUDGE_CRASH_REPEAT}" = "true" ]; then
	echo "Review-blocked comment for this judge crash (head ${AUTOFIX_FAILURE_HEAD_SHA}, reason ${RB_JUDGE_CRASH_REASON}) already exists on PR #${PR_NUMBER}; not posting a duplicate."
elif [ "${RB_JUDGE_FRESHNESS_REPEAT}" = "true" ]; then
	echo "Review-blocked comment for this base-freshness merge deferral (head ${AUTOFIX_FAILURE_HEAD_SHA}) already exists on PR #${PR_NUMBER}; not posting a duplicate."
elif ! gh api "repos/${AUTOFIX_STEP_REPOSITORY}/issues/${PR_NUMBER}/comments" -f body="${BODY}" >/dev/null; then
  echo "::warning::Failed to post review-blocked comment on PR #${PR_NUMBER}."
fi

# Hand-over (replace-claude-sessions plan Phase 7, Q13): when the
# judge itself gave up (no usable output, an unsafe action it may
# not take, or a follow-up it could not describe), the PR gets
# ai:needs-human so the unblock scan picks it up. Transient gates
# keep retrying through stall recovery without a label.
# Issue #12038: a judge that gave up only because the model provider or the
# Claude key broker was down (RB_JUDGE_PROVIDER_UNAVAILABLE=true) is not
# handed to a person: its labels are outage-marked and the outage resume
# re-dispatches the review once the provider answers again.
case "${RB_JUDGE_PROVIDER_UNAVAILABLE:-}:${JUDGE_SKIP_REASON:-}" in
  true:llm_failed*|true:json_parse_failed*)
    echo "UNBLOCK_HANDOVER pr=${PR_NUMBER} stop=rb_judge reason=${JUDGE_SKIP_REASON} outcome=skipped skip_reason=provider_unavailable"
    RB_HANDOVER_EFFECTIVE_SKIP_REASON=""
    ;;
  *)
    RB_HANDOVER_EFFECTIVE_SKIP_REASON="${JUDGE_SKIP_REASON:-}"
    ;;
esac
case "${RB_HANDOVER_EFFECTIVE_SKIP_REASON}" in
  llm_failed*|json_parse_failed*|missing_followup_details|merged_pr_unsafe_action|auto_merge_disabled|fix_no_changes_exhausted)
    if ! gh api -X POST "repos/${AUTOFIX_STEP_REPOSITORY}/issues/${PR_NUMBER}/labels" -f "labels[]=ai:needs-human" >/dev/null; then
      echo "::warning::Failed to add ai:needs-human to PR #${PR_NUMBER} for the unblock judge."
    fi
    echo "UNBLOCK_HANDOVER pr=${PR_NUMBER} stop=rb_judge reason=${JUDGE_SKIP_REASON} outcome=labelled"
    if [ "${JUDGE_SKIP_REASON}" = "auto_merge_disabled" ]; then
      # Issue #10717: the manual merge is a human step; record it as a
      # merge-<pr> entry on the ai:operator-step tracker. The review bundle
      # may not stage operator_step_issue.py, so fall back to the
      # .codex-workflow-src checkout only when it is verified at SCRIPT_REF
      # (same check the workflow step applies to this script's fallback).
      # Subshell + || true: fail-open under this file's set -euo pipefail.
      RB_GATE_OP_DIR=""
      if [ -n "${SUPPORT_SCRIPTS_DIR:-}" ] && [ -f "${SUPPORT_SCRIPTS_DIR}/operator_step_issue.py" ] \
        && [ ! -L "${SUPPORT_SCRIPTS_DIR}/operator_step_issue.py" ] && [ -f "${SUPPORT_SCRIPTS_DIR}/label_helpers.sh" ] \
        && [ ! -L "${SUPPORT_SCRIPTS_DIR}/label_helpers.sh" ]; then
        RB_GATE_OP_DIR="${SUPPORT_SCRIPTS_DIR}"
      elif [ -n "${GITHUB_WORKSPACE:-}" ] && [ -f "${GITHUB_WORKSPACE}/.codex-workflow-src/scripts/label_helpers.sh" ] \
        && [ ! -L "${GITHUB_WORKSPACE}/.codex-workflow-src/scripts/label_helpers.sh" ] \
        && [[ "${SCRIPT_REF:-}" =~ ^[0-9a-f]{40}$ ]] && [ "${REVIEW_SUPPORT_SOURCE_VERIFIED_SHA:-}" = "${SCRIPT_REF}" ] \
        && [ "$(env -u GIT_DIR -u GIT_WORK_TREE git -C "${GITHUB_WORKSPACE}/.codex-workflow-src" rev-parse HEAD 2>/dev/null || true)" = "${SCRIPT_REF}" ]; then
        RB_GATE_OP_DIR="${GITHUB_WORKSPACE}/.codex-workflow-src/scripts"
      fi
      if [ -n "${RB_GATE_OP_DIR}" ]; then
        ( source "${RB_GATE_OP_DIR}/label_helpers.sh" >/dev/null 2>&1 \
          && gate_operator_step_upsert "${AUTOFIX_STEP_REPOSITORY}" "merge-${PR_NUMBER}" \
            "Manual merge of PR #${PR_NUMBER}" "Merge PR #${PR_NUMBER}" \
            "Merge PR #${PR_NUMBER}, or set \`ENABLE_AUTO_MERGE\`." ) || true
      else
        echo "::warning::GATE_OPERATOR_STEP operator_step_issue.py is not in the review support bundle and no verified .codex-workflow-src copy exists; operator step merge-${PR_NUMBER} was not recorded." >&2
        echo "GATE_OPERATOR_STEP key=merge-${PR_NUMBER} outcome=failed reason=helper_missing" >&2
      fi
    fi
    ;;
esac
