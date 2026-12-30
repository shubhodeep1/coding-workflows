#!/usr/bin/env bash
# Head-gate state for the review sweep (review_autofix_sweep.yml).
#
# Sourced by the "Enumerate open PRs and dispatch internal-review.yml" step
# from the trusted default-branch checkout (.ci-rerun-support). Not a manual
# script: nothing here runs when the file is executed directly.
#
# Why: the sweep dispatched internal-review.yml for every open non-draft PR
# without an active review run, including heads whose ai-review/head-gate is
# already success. On 2026-11-17 08:30 (run 44047353968) 5 of 15 dispatches
# were such heads; PR #9239 collected 40 head-gate statuses on one head since
# 2026-11-11 because its final CI `lint` failed and every review run ended
# `required_checks_failed`. The final-CI safety net
# (scripts/review_final_ci_sweep.sh) also spent its per-tick cap on
# gate-pending heads (`checked=10 gate_not_success=10 ensured=0`), because it
# could only learn a head's gate state by reading it, one head at a time.
#
# review_sweep_annotate_head_gate <owner/repo>
#   stdin:  the sweep's open-PR snapshot, a JSON array of objects that carry
#           `number` and `head_sha`.
#   stdout: the same array; each row gains `head_gate_state`, the lowercase
#           state of the `ai-review/head-gate` commit status on that PR's
#           head (`success`, `pending`, `failure`, `error`, `expected`, or
#           `absent` when the head has no such status). A row whose head moved
#           between the two reads, or that the read did not return, gets no
#           field (callers treat that as unknown).
#           An annotated row also gains `head_committed_at`, the head commit's
#           committer date normalised to UTC (`YYYY-MM-DDTHH:MM:SSZ`), when
#           GitHub returned a parseable one; the same query field, so no extra
#           call. An annotated row also gains `ci_final_state` (issue #10489), the
#           lowercase state of the head's `ci/final` commit status (`absent`
#           when there is none), from a `ciFinal` alias in the same query;
#           scripts/review_final_ci_sweep.sh skips a head whose `ci/final` is
#           already success (the review gate's activation-log fast path). scripts/review_sweep_round_cap.sh counts a PR's review rounds
#           from that time, so dispatches of an earlier head do not count
#           against a new push.
#   API:    one GraphQL query per 100 open PRs (`gh api graphql --paginate`),
#           aliased over `repository.pullRequests(states: OPEN)`, so a tick
#           with N open PRs costs ceil(N / 100) calls (§15). It replaces the
#           per-head `GET commits/<sha>/status` reads the final-CI sweep made
#           for every annotated head.
#   Fail-open: any read or parse failure prints the input unchanged and logs
#           `REVIEW_SWEEP_HEAD_GATE outcome=read_failed`; callers then behave
#           exactly as before this helper existed.
#
# review_sweep_final_ci_state <owner/repo> <head sha> [<workflow file>]
#   Needs scripts/pr_checks_lib.sh sourced (it uses that file's
#   PR_FINAL_CI_JQ_DECISION_DEF; without it the answer is read_failed).
#   stdout: one word for the final-CI runs of <workflow file> (default
#           ci.yml) on <head sha>, the same decision `_pr_ensure_final_ci` makes: `in_flight` (a run not completed),
#           `success`, `failure` (a full, non-sync-quick run failed and none
#           succeeded), `none` (no run, or only cancelled / timed-out /
#           sync-quick-failed runs: the final CI will be dispatched again), or
#           `read_failed`.
#   API:    one `GET actions/workflows/<file>/runs?head_sha=<sha>&per_page=20`.
#           The sweep calls it only for a gate-success head that is about to
#           be dispatched, so at most one call per such head per tick.
#   Fail-open: `read_failed` never suppresses a dispatch.
#   Failed-at (issue #10712): when the answer is `failure` and
#           REVIEW_SWEEP_FINAL_CI_FAILED_AT_FILE (default unset) names a path
#           that is not a symlink, the newest `created_at`
#           (`YYYY-MM-DDTHH:MM:SSZ`) of the full (not `[sync-quick]` or
#           `[delta]`), failed runs for that head and workflow is written
#           there, from the same runs read (no extra call). Nothing is written
#           for any other answer or when no such run carries a usable time.
#           `created_at`, not `updated_at`: the failed run's own hand-back
#           (review_final_ci_failed.sh) dispatches the repair round before
#           the run completes. stdout is unchanged.
#
# review_sweep_final_ci_repair_retry <owner/repo> <pr> <head sha> <failed at>
#   <pr runs json> <truncated> <window start>
#   Issue #10712: the sweep skips an approved head whose final CI failed
#   (`approved_head_final_ci_failed`) because the failed run's hand-back
#   dispatches one repair review round. When that round dies on
#   infrastructure (PR #10702, 2026-12-05: the runner shut down, exit 143),
#   nothing else retries it. This decides whether the sweep dispatches the
#   review again instead of skipping.
#   <failed at>: the failed-at time above. <pr runs json>: the PR's array
#   from review_sweep_round_counts' REVIEW_SWEEP_ROUND_RUNS_FILE
#   (scripts/review_sweep_round_cap.sh). <truncated>: that file's flag
#   (`true` when the file is missing). <window start>: that file's
#   `window_start` (the listing's created>= cutoff, empty when missing).
#   SWEEP_FINAL_CI_REPAIR_INFRA_RETRIES (default 2; 0 off; 0-9999) bounds the
#   retries per head. `used` = the repair runs created since <failed at>
#   beyond the first, plus every re-run attempt (`run_attempt` - 1) of them,
#   whoever made it (this sweep, the poller's review-runner-lost re-run or a
#   person), so both tools share one bound. <failed at> is the failed run's
#   created_at (the hand-back dispatches before that run completes), so a
#   review the sweep dispatched while that final CI was still running (an
#   approved head not reported MERGEABLE) also counts: such a head gets
#   fewer retries, never more (fail-closed).
#   stdout: exactly one line, `retry <run> <used> <max>` or
#           `skip <reason> <run|none> <used> <max>`. Reasons, checked in
#           order: disabled (max 0), listing_unavailable (bad input, a
#           truncated or missing listing or window start),
#           failed_at_unavailable (no usable failed-at time),
#           failed_ci_outside_window (the failed final CI is older than the
#           listing's window start, so its repair history may be cut off),
#           no_repair_run, repair_in_flight (the newest repair run is not
#           completed, or an older one is in_progress), repair_finished (the
#           newest repair run did not end cancelled or failure),
#           repair_retry_budget_exhausted, not_infra, unverified.
#   Infrastructure failure: scripts/ci_cancelled_rerun.py
#           classify-review-runner-lost answers `runner_lost` for the newest
#           repair run's newest attempt (every failed job, or every
#           cancelled job when none failed, carries a runner-loss or shutdown
#           annotation, nothing else). The
#           failure_class=memory_limit signal is not read (it needs a job-log
#           download, and since #10660 a memory kill no longer ends the run).
#   API (§14): none until the last step; then one jobs GET plus at most
#           MAX_FAILED_JOBS_CLASSIFIED (10) annotation GETs, only for an
#           approved head whose final CI failed, whose newest repair run ended
#           cancelled or failure and that has retries left. The verdict is not
#           cached, so this cost recurs on every sweep tick while the head
#           stays in that state (bounded by the round-cap window).
#   Fail-closed: every answer except `retry` keeps today's skip. Returns 0.
#
# Verdict-wait fields (issue #9991): the same query (same number of calls)
#   also reads the PR's mergeable state and autoMergeRequest, the head-gate
#   status's createdAt and two more contexts on the same head status:
#   ai-review/judge-merge-pending (the review-blocked judge's head-bound
#   deferral, #9987) and ai-review/verdict-wait-alert (the once-per-head alert
#   marker below). An annotated row gains `head_gate_created_at`,
#   `judge_merge_pending_state`, `judge_merge_pending_created_at`,
#   `auto_merge_enabled_at`, `mergeable` (MERGEABLE, CONFLICTING, UNKNOWN or
#   null) and `verdict_wait_alerted` (bool). `mergeable`, not
#   mergeStateStatus: GitHub reports mergeStateStatus BLOCKED for every PR in
#   a query that asks for three or more, and computing it slows a 100-PR page.
#
# Judge final-CI wait (issue #11092): the judgeMergePending selection also
#   reads the status description, and an annotated row gains
#   `judge_merge_pending_reason`: `final_ci` when the description says
#   `waiting for final CI` (the review-blocked judge's checks wait timed out
#   with the required CI check not green, rb_judge_mark_final_ci_wait in
#   scripts/review_rb_judge.sh), `lease` for any other mark, null without one.
#
# review_sweep_judge_final_ci_wait <owner/repo> <row json>
#   For an annotated row whose head_gate_state is not success, whose
#   judge-merge-pending mark is `success` with reason `final_ci` and that
#   GitHub reports MERGEABLE: reads the head's final CI state with
#   review_sweep_final_ci_state (ci.yml) and prints `skip none` or
#   `skip in_flight` while the final CI is missing or running (the sweep's
#   "Ensure the final CI run" step dispatches it; re-running the judge would
#   only use up a review round). Prints nothing (dispatch the review as
#   before) for success, failure or read_failed, and for every other row.
#   VERDICT_WAIT_DISPATCH_SKIP_ENABLED=false turns it off (prints nothing).
#   API: one `GET actions/workflows/ci.yml/runs?head_sha=` per such row, none
#        for any other row.
#   Log (stderr): `RB_JUDGE_MERGE_WAIT pr=<n> head=<sha> reason=final_ci_<state>
#        source=sweep action=skip|dispatch`.
#   Fail-open: returns 0; a failed read dispatches.
#
# review_sweep_verdict_wait_reason <row json>
#   stdout: `final_ci_merge_pending` or `auto_merge_waiting` when the row's
#           head already has a verdict (head_gate_state success) and only waits
#           to merge, else nothing. Only a head GitHub reports `MERGEABLE`
#           qualifies: a conflicted head (or one not computed yet) prints
#           nothing, because a review run is what resolves conflicts.
#   API:    none (pure jq over the annotated row).
#
# review_sweep_verdict_wait_alert <owner/repo> <row json> <dry_run> [<skip reason>]
#   One alert per head that has had a verdict for VERDICT_WAIT_ALERT_HOURS
#   (default 6; 0 off) without merging. Waiting since: the earlier of
#   head_gate_created_at and auto_merge_enabled_at for a head-gate success,
#   else judge_merge_pending_created_at. The blocker is the merge lease holder
#   (label MERGE_LEASE_WAIT_LABEL; one _merge_lease_read per base per tick),
#   named only while the lease is live and the holder PR is open (one
#   `GET pulls/<holder>` per base per tick, fail-open; with 2+ live holders
#   and the primary not open, one more read names the next live row when it
#   is open), else `merge lease queue (no holder)` (issue #11342),
#   `final CI queued or running` (FINAL_CI_MERGE_PENDING_LABEL), or
#   _pr_ruleset_required_check_blockers' summary (e.g. `ci/final (missing)`).
#   <skip reason> (optional): `auto_merge_waiting` reads the ruleset blocker
#   even when FINAL_CI_MERGE_PENDING_LABEL is set (with the merge train off
#   nothing removes that label, so it does not mean a final CI is running).
#   `final_ci_in_flight` (the sweep's runs read saw the final CI queued or
#   running) names `final CI queued or running` without the ruleset reads,
#   unless the head waits for the merge lease.
#   Sent with tg_send_msg (WARNING; delivered when it returns a message id,
#   telegram_unconfigured when tg_alert_configured WARNING fails); only after
#   a delivered send is the
#   head-bound ai-review/verdict-wait-alert status posted, which the next
#   tick's query reads back, so the alert is raised once per head.
#   API: none until the threshold; then at most one blocker read set, one
#   Telegram send and one status POST per head, once.
#   Log: `VERDICT_WAIT_ALERT pr=<n> head=<sha> waited_hours=<h>
#        threshold_hours=<t> blocker=<text>
#        outcome=sent|not_delivered|telegram_unconfigured|marker_failed|dry_run`.
#   Fail-open: returns 0 always; a missing field sends nothing.
#
# Logs: `REVIEW_SWEEP_HEAD_GATE outcome=<annotated|read_failed> prs=<n>
#       annotated=<n> success=<n> priority=<n>` on stderr (the step prints it).
#
# Priority lane (issue #10048; helpers and env in scripts/pr_checks_lib.sh).
# While PRIORITY_LANE_ENABLED is on and MERGE_TRAIN_PRIORITY_LABELS or
# (issue #11108) MERGE_LEASE_PRIORITY_HEAD_PREFIXES is not empty, so
# MERGE_TRAIN_PRIORITY_LABELS=none alone does not turn the lane off (use
# PRIORITY_LANE_ENABLED=false), review_sweep_annotate_head_gate sends
# REVIEW_SWEEP_HEAD_GATE_PRIORITY_QUERY instead: the same query plus each
# PR's headRefName, isCrossRepository and closingIssuesReferences (with the
# limits of the merge train's _mt_pr_meta_prefetch), (issue #11757) the PR's
# own labels (first 50) and the repository's `ai:priority` label. Same number
# of calls. Each annotated row gains
# `priority_lane` (true only for a verified linked-issue label, a wanted label
# on a same-repository PR itself whose headRefName equals its listed head
# (issue #11757), or, issue
# #11108, a same-repository head matching MERGE_LEASE_PRIORITY_HEAD_PREFIXES
# such as a forward merge from stable, the heads the merge-lease queue ranks
# first; pr_priority_lane_verified), and the array is reordered priority-first (a
# stable partition). When that label does not exist yet it is created once
# (ensure_label_exists from scripts/label_helpers.sh, in a subshell). With the
# lane off, the query and the output are as before.
#
# review_sweep_priority_lane_hold <owner/repo> <default branch> <snapshot
# json> <hold file>
#   stdout: `<true|false> <priority csv|-> <hold since epoch|->`; the same
#           values go to <hold file> as `hold=<true|false>`, `priority=<csv|->`
#           and `since=<epoch|->` lines (read by
#           scripts/review_final_ci_sweep.sh through
#           FINAL_CI_SWEEP_PRIORITY_LANE_FILE).
#   API (§14): one paginated `GET actions/runs?status=queued` read, made only
#           while the lane is on, PRIORITY_LANE_MAX_DEFER_MINUTES > 0 and the
#           snapshot holds a priority PR. The sweep's existing run snapshots
#           (snapshot_active_review_runs) list only internal-review.yml and
#           review_autofix.yml runs; no existing sweep call lists the
#           security-audit.yml or final ci.yml runs, so this one read covers
#           all three.
#   Fail-open: a failed read prints `false`; no PR is held back.
#   Log: `PRIORITY_LANE_HOLD outcome=active|none|read_failed|disabled
#        [pr=<n> age_min=<m>]` on stderr.
#   Lease holders (issue #11418): with PRIORITY_LANE_LEASE_HOLDERS_ENABLED on
#   (default true) and PRIORITY_LANE_MAX_DEFER_MINUTES > 0, the live
#   merge-lease holders of <default branch> count as priority PRs for the
#   pressure check (_pr_priority_lane_lease_holders in scripts/pr_checks_lib.sh).
#   API (§14): the open-PR list, head-gate GraphQL query, active review-run
#   snapshot and queued-runs listing carry no lease record. The only other
#   lease read in the sweep step is review_sweep_verdict_wait_alert's, which
#   runs later in the tick; this read therefore leaves a snapshot
#   (review_sweep_lease_snapshot_path, under RUNNER_TEMP) that the alert
#   reuses for the default branch, so the lease is still read once per base
#   per tick: one `GET git/matching-refs/` plus one `GET git/commits/<sha>`
#   when the ref exists, never one per PR. With holders but no
#   label-priority PR, the queued-runs read above runs too.
#   A hold started by a holder's run adds ` holder=<pr>` to the active line;
#   a failed lease read adds ` holders=read_failed` to the hold line and
#   gives no holder pressure (fail-open). With live holders, stdout gains a
#   4th field (the holders csv) and <hold file> a `holders=<csv>` line;
#   without them both stay as before, byte for byte. `priority=` keeps only
#   the label / head-prefix priority PRs.

# review_sweep_final_ci_state shares _pr_ensure_final_ci's decision jq; load
# the library beside this file (definitions only) when the caller has not.
if [ -z "${PR_FINAL_CI_JQ_DECISION_DEF:-}" ] && [ -f "${BASH_SOURCE[0]%/*}/pr_checks_lib.sh" ]; then
	# shellcheck source=/dev/null
	source "${BASH_SOURCE[0]%/*}/pr_checks_lib.sh" 2>/dev/null || true
fi

# Priority-lane annotation (issue #10048) also needs the label catalogue;
# label_helpers.sh is sourced only in the subshell that creates the label.
REVIEW_SWEEP_HEAD_GATE_SCRIPT_DIR="${BASH_SOURCE[0]%/*}"

# Verdict-wait switches (issue #9991) live in scripts/pr_checks_lib.sh; the
# same rules here when that library is not beside this file.
if ! declare -F _pr_verdict_wait_enabled >/dev/null 2>&1; then
	_pr_verdict_wait_enabled()
	{
		case "$(printf '%s' "${VERDICT_WAIT_DISPATCH_SKIP_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
			true|1|yes|on) return 0 ;;
		esac
		return 1
	}
fi
if ! declare -F _pr_verdict_wait_alert_hours >/dev/null 2>&1; then
	_pr_verdict_wait_alert_hours()
	{
		local vwa_hours="${VERDICT_WAIT_ALERT_HOURS:-6}"
		if ! [[ "${vwa_hours}" =~ ^[0-9]{1,5}$ ]]; then
			echo "::warning::VERDICT_WAIT_ALERT_HOURS is not a non-negative integer; using 6." >&2
			vwa_hours=6
		fi
		echo "$((10#${vwa_hours}))"
	}
fi
# Lease holder per base, read once per tick (review_sweep_verdict_wait_alert).
declare -gA REVIEW_SWEEP_VERDICT_WAIT_LEASE_HOLDER=()

# review_sweep_lease_snapshot_path <base> (issue #11418): the per-tick lease
# snapshot file of <base> under RUNNER_TEMP (`/` in the base becomes `%`,
# which a valid base never contains). Returns 1 without RUNNER_TEMP or for an
# invalid base.
review_sweep_lease_snapshot_path()
{
	local rsl_base="${1:-}"
	[ -n "${RUNNER_TEMP:-}" ] && [ -d "${RUNNER_TEMP}" ] || return 1
	declare -F _merge_lease_valid_base >/dev/null 2>&1 && _merge_lease_valid_base "${rsl_base}" || return 1
	printf '%s/review-sweep-lease-%s.txt' "${RUNNER_TEMP}" "${rsl_base//\//%}"
}

# review_sweep_lease_snapshot_read <base> (issue #11418): prints
# `<rc> <pr|-> <held> <rows csv|->` from the snapshot the priority-lane hold's
# lease read wrote this tick (_pr_priority_lane_lease_holders), so the
# verdict-wait alert reuses that read instead of a second one. Returns 1
# (the caller reads the lease itself) when there is no snapshot, it is a
# symlink, any line is malformed, or it was written by another shell
# (tick=<$$> differs). No API call.
review_sweep_lease_snapshot_read()
{
	local rsr_path rsr_tick rsr_rc rsr_pr rsr_held rsr_rows
	rsr_path="$(review_sweep_lease_snapshot_path "${1:-}")" || return 1
	[ -f "${rsr_path}" ] && [ ! -L "${rsr_path}" ] || return 1
	[ "$(grep -c . "${rsr_path}" 2>/dev/null)" = "5" ] || return 1
	! grep -Evqx 'tick=[0-9]{1,10}|rc=[02]|pr=([1-9][0-9]{0,9}|-)|held=(true|false)|rows=([1-9][0-9]{0,9}(,[1-9][0-9]{0,9})*|-)' "${rsr_path}" 2>/dev/null || return 1
	rsr_tick="$(sed -n 's/^tick=//p' "${rsr_path}" | head -n1)"
	[ "${rsr_tick}" = "$$" ] || return 1
	rsr_rc="$(sed -n 's/^rc=//p' "${rsr_path}" | head -n1)"
	rsr_pr="$(sed -n 's/^pr=//p' "${rsr_path}" | head -n1)"
	rsr_held="$(sed -n 's/^held=//p' "${rsr_path}" | head -n1)"
	rsr_rows="$(sed -n 's/^rows=//p' "${rsr_path}" | head -n1)"
	[ -n "${rsr_rc}" ] && [ -n "${rsr_pr}" ] && [ -n "${rsr_held}" ] && [ -n "${rsr_rows}" ] || return 1
	echo "${rsr_rc} ${rsr_pr} ${rsr_held} ${rsr_rows}"
}

REVIEW_SWEEP_HEAD_GATE_QUERY='query($owner: String!, $name: String!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, first: 100, after: $endCursor) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number
        headRefOid
        mergeable
        autoMergeRequest { enabledAt }
        commits(last: 1) { nodes { commit { oid committedDate status {
          context(name: "ai-review/head-gate") { state createdAt }
          judgeMergePending: context(name: "ai-review/judge-merge-pending") { state createdAt description }
          verdictWaitAlert: context(name: "ai-review/verdict-wait-alert") { state }
          ciFinal: context(name: "ci/final") { state }
        } } } }
      }
    }
  }
}'

# REVIEW_SWEEP_HEAD_GATE_QUERY plus the priority-lane fields (issue #10048).
REVIEW_SWEEP_HEAD_GATE_PRIORITY_QUERY='query($owner: String!, $name: String!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    priorityLabel: label(name: "ai:priority") { name }
    pullRequests(states: OPEN, first: 100, after: $endCursor) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number
        headRefOid
        headRefName
        isCrossRepository
        closingIssuesReferences(first: 10) { nodes { number labels(first: 50) { nodes { name } } } }
        labels(first: 50) { nodes { name } }
        mergeable
        autoMergeRequest { enabledAt }
        commits(last: 1) { nodes { commit { oid committedDate status {
          context(name: "ai-review/head-gate") { state createdAt }
          judgeMergePending: context(name: "ai-review/judge-merge-pending") { state createdAt description }
          verdictWaitAlert: context(name: "ai-review/verdict-wait-alert") { state }
          ciFinal: context(name: "ci/final") { state }
        } } } }
      }
    }
  }
}'

review_sweep_annotate_head_gate()
{
	local gate_repo="${1:-}" gate_input gate_pages gate_output gate_summary
	local gate_query="${REVIEW_SWEEP_HEAD_GATE_QUERY}" gate_prio=false gate_prio_labels='[]' gate_head_prefixes='[]'
	# Without scripts/pr_checks_lib.sh the lane stays off; this stub keeps the
	# jq program compiling so the head-gate annotation works as before.
	local gate_jq_def="${PR_PRIORITY_LANE_JQ_DEF:-}"
	[ -n "${gate_jq_def}" ] || gate_jq_def='def pr_priority_lane_verified($p; $w): null; def pr_priority_lane_verified($p; $w; $hp): null;'
	gate_input="$(cat)"
	if ! [[ "${gate_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || [[ "${gate_repo}" == *..* ]] \
		|| ! printf '%s' "${gate_input}" | jq -e 'type == "array"' >/dev/null 2>&1; then
		echo "REVIEW_SWEEP_HEAD_GATE outcome=read_failed reason=invalid_input" >&2
		printf '%s\n' "${gate_input}"
		return 0
	fi
	if [ -n "${PR_PRIORITY_LANE_JQ_DEF:-}" ] && declare -F _pr_priority_lane_enabled >/dev/null 2>&1 \
		&& _pr_priority_lane_enabled && declare -F _pr_priority_lane_settings >/dev/null 2>&1; then
		_pr_priority_lane_settings
		# Head prefixes alone also turn the lane on (issue #11108), as
		# _merge_lease_order_key ranks them with MERGE_TRAIN_PRIORITY_LABELS off.
		if [ "${PRIORITY_LANE_LABELS_JSON:-[]}" != "[]" ] || [ "${PRIORITY_LANE_HEAD_PREFIXES_JSON:-[]}" != "[]" ]; then
			gate_prio=true
			gate_prio_labels="${PRIORITY_LANE_LABELS_JSON}"
			gate_query="${REVIEW_SWEEP_HEAD_GATE_PRIORITY_QUERY}"
			# Head prefixes (issue #11108); anything but a JSON array gives [].
			if printf '%s' "${PRIORITY_LANE_HEAD_PREFIXES_JSON:-[]}" | jq -e 'type == "array"' >/dev/null 2>&1; then
				gate_head_prefixes="${PRIORITY_LANE_HEAD_PREFIXES_JSON:-[]}"
			fi
		fi
	fi
	gate_pages="$(gh api graphql --paginate -f query="${gate_query}" \
		-f owner="${gate_repo%%/*}" -f name="${gate_repo#*/}" 2>/dev/null | jq -s 'if all(.[]; type == "object" and (.data.repository.pullRequests.nodes | type) == "array") and length > 0 then . else error("bad page") end' 2>/dev/null || true)"
	if [ -z "${gate_pages}" ]; then
		echo "REVIEW_SWEEP_HEAD_GATE outcome=read_failed reason=graphql prs=$(printf '%s' "${gate_input}" | jq 'length')" >&2
		printf '%s\n' "${gate_input}"
		return 0
	fi
	# The `ai:priority` label is created once, when the lane is on, the label
	# is in the list and GitHub answered that it does not exist (issue #10048).
	if [ "${gate_prio}" = "true" ] && printf '%s' "${gate_prio_labels}" | jq -e 'index("ai:priority") != null' >/dev/null 2>&1 \
		&& printf '%s' "${gate_pages}" | jq -e '(.[0].data.repository | has("priorityLabel")) and .[0].data.repository.priorityLabel == null' >/dev/null 2>&1; then
		if ( source "${REVIEW_SWEEP_HEAD_GATE_SCRIPT_DIR}/label_helpers.sh" >/dev/null 2>&1 \
			&& ensure_label_exists "ai:priority" "${gate_repo}" ) >/dev/null 2>&1; then
			echo "PRIORITY_LANE_LABEL outcome=created label=ai:priority" >&2
		else
			echo "::warning::PRIORITY_LANE_LABEL outcome=create_failed label=ai:priority" >&2
		fi
	fi
	gate_output="$(printf '%s' "${gate_input}" | jq -c --argjson pages "${gate_pages}" --argjson prio_on "${gate_prio}" \
		--argjson wanted "${gate_prio_labels}" --argjson head_prefixes "${gate_head_prefixes}" --arg prefix "${MERGE_TRAIN_HEAD_REF_PREFIX:-ai/issue-}" "${gate_jq_def}"'
		# committedDate is a GitTimestamp: ISO-8601 in the committer offset,
		# not UTC. Normalise it so it compares with run created_at.
		def gate_utc_ts:
			try (if type == "string" then
				((capture("^(?<d>[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(\\.[0-9]+)?(?<z>Z|(?<s>[+-])(?<h>[0-9]{2}):?(?<m>[0-9]{2}))$")) // null) as $t
				| if $t == null then null
					else ((($t.d + "Z") | fromdateiso8601)
						- (if $t.z == "Z" then 0 else (($t.h | tonumber) * 3600 + ($t.m | tonumber) * 60) * (if $t.s == "-" then -1 else 1 end) end))
						| todateiso8601 end
			else null end) catch null;
		([$pages[].data.repository.pullRequests.nodes[]
			| select(type == "object" and ((.number // null) | type) == "number")
			| ((.commits.nodes // [])[0].commit // {}) as $c
			| select(($c.oid // "") == (.headRefOid // "") and ($c.oid // "") != "")
			| {key: (.number | tostring),
				value: {sha: $c.oid, state: (($c.status.context.state // "absent") | ascii_downcase), committed_at: ($c.committedDate | gate_utc_ts),
					ci_final: (if ($c.status.ciFinal.state | type) == "string" then ($c.status.ciFinal.state | ascii_downcase) else "absent" end),
					vw: {head_gate_created_at: ($c.status.context.createdAt | gate_utc_ts),
						judge_merge_pending_state: (if ($c.status.judgeMergePending.state | type) == "string" then ($c.status.judgeMergePending.state | ascii_downcase) else null end),
						judge_merge_pending_created_at: ($c.status.judgeMergePending.createdAt | gate_utc_ts),
						# Issue #11092: which wait the judge recorded (same query, no call).
						judge_merge_pending_reason: (if ($c.status.judgeMergePending.state | type) != "string" then null
							elif ((($c.status.judgeMergePending.description // "") | tostring) | contains("waiting for final CI")) then "final_ci"
							else "lease" end),
						auto_merge_enabled_at: (.autoMergeRequest.enabledAt? | gate_utc_ts),
						mergeable: (if (.mergeable | type) == "string" then (.mergeable | ascii_upcase) else null end),
						verdict_wait_alerted: ((($c.status.verdictWaitAlert.state // "") | ascii_downcase) == "success")},
					pl: {gh_head_ref: (.headRefName // null), cross_repo: (if (.isCrossRepository | type) == "boolean" then .isCrossRepository else null end),
						# Issue #11757: labels on the PR itself (same query, no call).
						pr_labels: (if (.labels.nodes | type) == "array" then [.labels.nodes[] | .name? // empty | strings] else null end),
						closing: (if (.closingIssuesReferences.nodes | type) == "array"
							then [.closingIssuesReferences.nodes[] | select(type == "object") | {number: .number, labels: [(.labels.nodes // [])[] | .name? // empty]}]
							else null end)}}}]
			| from_entries) as $gate
		| map(if type == "object" and ($gate[(.number | tostring)] // null) != null
				and $gate[(.number | tostring)].sha == (.head_sha // "")
			then . + {head_gate_state: $gate[(.number | tostring)].state, ci_final_state: $gate[(.number | tostring)].ci_final}
				+ (if ($gate[(.number | tostring)].committed_at | type) == "string"
					then {head_committed_at: $gate[(.number | tostring)].committed_at} else {} end)
				# Verdict-wait fields (issue #9991): same query, no extra call.
				+ ($gate[(.number | tostring)].vw // {})
				+ (if $prio_on then
					{priority_lane: ((($gate[(.number | tostring)].pl + {head_ref: (.head_ref // "")})
						| pr_priority_lane_verified($prefix; $wanted; $head_prefixes)) == true)}
					else {} end)
			else . end)
		| if $prio_on then (map(select(type == "object" and .priority_lane == true)) + map(select((type == "object" and .priority_lane == true) | not))) else . end' 2>/dev/null || true)"
	if [ -z "${gate_output}" ] || ! printf '%s' "${gate_output}" | jq -e 'type == "array"' >/dev/null 2>&1; then
		echo "REVIEW_SWEEP_HEAD_GATE outcome=read_failed reason=parse prs=$(printf '%s' "${gate_input}" | jq 'length')" >&2
		printf '%s\n' "${gate_input}"
		return 0
	fi
	gate_summary="$(printf '%s' "${gate_output}" | jq -r '"prs=\(length) annotated=\([.[] | select(.head_gate_state != null)] | length) success=\([.[] | select(.head_gate_state == "success")] | length) priority=\([.[] | select(.priority_lane == true)] | length)"')"
	echo "REVIEW_SWEEP_HEAD_GATE outcome=annotated ${gate_summary}" >&2
	printf '%s\n' "${gate_output}"
	return 0
}

review_sweep_final_ci_state()
{
	local fci_repo="${1:-}" fci_sha="${2:-}" fci_wf="${3:-ci.yml}" fci_runs
	if ! [[ "${fci_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || [[ "${fci_repo}" == *..* ]] \
		|| ! [[ "${fci_sha}" =~ ^[0-9a-f]{40}$ ]] || ! [[ "${fci_wf}" =~ ^[A-Za-z0-9._-]+\.ya?ml$ ]]; then
		echo "read_failed"
		return 0
	fi
	fci_runs="$(gh api "repos/${fci_repo}/actions/workflows/${fci_wf}/runs?head_sha=${fci_sha}&per_page=20" 2>/dev/null || echo "")"
	# The decision jq is _pr_ensure_final_ci's own (PR_FINAL_CI_JQ_DECISION_DEF
	# in scripts/pr_checks_lib.sh); without that library nothing is decided.
	if [ -z "${PR_FINAL_CI_JQ_DECISION_DEF:-}" ]; then
		echo "read_failed"
		return 0
	fi
	case "$(printf '%s' "${fci_runs}" | jq -r --arg path ".github/workflows/${fci_wf}" --arg sha "${fci_sha}" "${PR_FINAL_CI_JQ_DECISION_DEF}"' _pr_final_ci_decision' 2>/dev/null | tail -n1)" in
		"exists in_flight") echo "in_flight" ;;
		"exists success") echo "success" ;;
		"exists failure")
			_review_sweep_final_ci_failed_at_write "${fci_runs}" "${fci_wf}" "${fci_sha}"
			echo "failure"
			;;
		"dispatch "*) echo "none" ;;
		*) echo "read_failed" ;;
	esac
	return 0
}

# Writes the failed-at time for review_sweep_final_ci_state (issue #10712).
_review_sweep_final_ci_failed_at_write()
{
	local fca_file="${REVIEW_SWEEP_FINAL_CI_FAILED_AT_FILE:-}" fca_at
	[ -n "${fca_file}" ] && [ ! -L "${fca_file}" ] || return 0
	fca_at="$(printf '%s' "${1:-}" | jq -r --arg path ".github/workflows/${2:-}" --arg sha "${3:-}" '
		[.workflow_runs[]?
			| select(type == "object")
			| select(((.path // "") | split("@") | .[0]) == $path)
			| select((.head_sha // "") == $sha)
			| select(((.display_title // "") | (endswith(" [sync-quick]") or endswith(" [delta]"))) | not)
			| select((.conclusion // "") == "failure")
			| (.created_at // "")
			| select(type == "string" and test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$"))]
		| max // empty' 2>/dev/null || true)"
	if [[ "${fca_at}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]]; then
		printf '%s\n' "${fca_at}" > "${fca_file}" 2>/dev/null || true
	fi
	return 0
}

review_sweep_final_ci_repair_retry()
{
	local frr_repo="${1:-}" frr_pr="${2:-}" frr_sha="${3:-}" frr_failed_at="${4:-}" frr_runs="${5:-}" frr_truncated="${6:-true}"
	local frr_window_start="${7:-}"
	local frr_max="${SWEEP_FINAL_CI_REPAIR_INFRA_RETRIES:-2}" frr_plan frr_kind frr_run frr_used frr_attempt frr_verdict
	local frr_helper="${REVIEW_SWEEP_HEAD_GATE_SCRIPT_DIR}/ci_cancelled_rerun.py"
	local frr_iso_re='^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$'
	if ! [[ "${frr_max}" =~ ^[0-9]{1,4}$ ]]; then
		# The value is echoed with only safe characters, at most 20 of them.
		echo "::warning::SWEEP_FINAL_CI_REPAIR_INFRA_RETRIES=$(printf '%s' "${frr_max}" | tr -cd 'A-Za-z0-9._-' | cut -c1-20) is not an integer from 0 to 9999; using 2." >&2
		frr_max=2
	fi
	frr_max=$((10#${frr_max}))
	if [ "${frr_max}" -eq 0 ]; then
		echo "skip disabled none 0 0"
		return 0
	fi
	if ! [[ "${frr_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || [[ "${frr_repo}" == *..* ]] \
		|| ! [[ "${frr_pr}" =~ ^[1-9][0-9]*$ ]] \
		|| ! [[ "${frr_sha}" =~ ^[0-9a-f]{40}$ ]] \
		|| [ "${frr_truncated}" != "false" ] \
		|| ! [[ "${frr_window_start}" =~ ${frr_iso_re} ]]; then
		echo "skip listing_unavailable none 0 ${frr_max}"
		return 0
	fi
	if ! [[ "${frr_failed_at}" =~ ${frr_iso_re} ]]; then
		echo "skip failed_at_unavailable none 0 ${frr_max}"
		return 0
	fi
	# The listing only holds runs created at or after its window start
	# (SWEEP_REVIEW_ROUND_WINDOW_HOURS): a failed final CI older than that
	# could have repair runs (and used retries) the listing no longer shows,
	# so neither no_repair_run nor the budget could be trusted. Fail closed.
	if [[ "${frr_failed_at}" < "${frr_window_start}" ]]; then
		echo "skip failed_ci_outside_window none 0 ${frr_max}"
		return 0
	fi
	# Pure jq over the runs the round-cap listing already returned (no call).
	frr_plan="$(printf '%s' "${frr_runs}" | jq -r --arg since "${frr_failed_at}" '
		def ok: type == "object"
			and ((.run | type) == "number") and .run >= 1 and (.run | floor) == .run
			and ((.created_at | type) == "string")
			and (.created_at | test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$"))
			and (((.run_attempt // 1) | type) == "number");
		if type != "array" or (all(.[]; ok) | not) then "invalid"
		else
			[.[] | select(.created_at >= $since)] as $r
			| if ($r | length) == 0 then "none"
			else
				($r | sort_by([.created_at, .run]) | last) as $n
				| ((($r | length) - 1) + ([$r[] | ((.run_attempt // 1) | floor | if . < 1 then 1 else . end) - 1] | add)) as $used
				| ($n.run_attempt // 1 | floor | if . < 1 then 1 else . end) as $attempt
				# In flight: the newest run, or an older one that is running. An
				# older run wedged in queued no longer hides a newer finished one.
				| if (($n.status // "") != "completed") or any($r[]; (.status // "") == "in_progress") then "in_flight \($n.run) \($used) \($attempt)"
				elif (($n.conclusion // "") as $c | ($c == "cancelled" or $c == "failure")) | not then "finished \($n.run) \($used) \($attempt)"
				else "candidate \($n.run) \($used) \($attempt)" end
			end
		end' 2>/dev/null || true)"
	read -r frr_kind frr_run frr_used frr_attempt <<< "${frr_plan}" || true
	if [ "${frr_kind:-}" = "none" ]; then
		echo "skip no_repair_run none 0 ${frr_max}"
		return 0
	fi
	if ! [[ "${frr_run:-}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${frr_used:-}" =~ ^[0-9]{1,6}$ ]] \
		|| ! [[ "${frr_attempt:-}" =~ ^[1-9][0-9]{0,3}$ ]]; then
		echo "skip listing_unavailable none 0 ${frr_max}"
		return 0
	fi
	case "${frr_kind}" in
		in_flight) echo "skip repair_in_flight ${frr_run} ${frr_used} ${frr_max}"; return 0 ;;
		finished) echo "skip repair_finished ${frr_run} ${frr_used} ${frr_max}"; return 0 ;;
		candidate) ;;
		*) echo "skip listing_unavailable none 0 ${frr_max}"; return 0 ;;
	esac
	if [ "${frr_used}" -ge "${frr_max}" ]; then
		echo "skip repair_retry_budget_exhausted ${frr_run} ${frr_used} ${frr_max}"
		return 0
	fi
	# §14: the sweep's existing reads are the round-cap runs listing (run
	# status and conclusion only) and the final-CI runs read (ci.yml runs);
	# neither carries job annotations, so whether the repair run lost its
	# runner needs this one jobs read plus its failed jobs' annotation reads.
	# Made only for a candidate that passed every gate above.
	frr_verdict=""
	if [ -f "${frr_helper}" ] && [ ! -L "${frr_helper}" ]; then
		frr_verdict="$(PYTHONDONTWRITEBYTECODE=1 timeout 180 python3 "${frr_helper}" classify-review-runner-lost \
			--repo "${frr_repo}" --run-id "${frr_run}" --attempt "${frr_attempt}" 2>/dev/null | tail -n1 || true)"
	fi
	case "${frr_verdict}" in
		runner_lost) echo "retry ${frr_run} ${frr_used} ${frr_max}" ;;
		genuine) echo "skip not_infra ${frr_run} ${frr_used} ${frr_max}" ;;
		*) echo "skip unverified ${frr_run} ${frr_used} ${frr_max}" ;;
	esac
	return 0
}

review_sweep_priority_lane_hold()
{
	local plh_repo="${1:-}" plh_db="${2:-}" plh_snapshot="${3:-}" plh_file="${4:-}"
	local plh_csv="" plh_now plh_cutoff=0 plh_upper plh_lower plh_runs plh_hit plh_hold=false plh_since=""
	# Lease holders (issue #11418): live holders csv, pressure csv, log note.
	local plh_holders="" plh_pressure_csv="" plh_lease_note="" plh_holder_note="" plh_lease_snap=""
	# A snapshot left by an earlier tick is never reused.
	plh_lease_snap="$(review_sweep_lease_snapshot_path "${plh_db}" 2>/dev/null)" || plh_lease_snap=""
	[ -z "${plh_lease_snap}" ] || rm -f -- "${plh_lease_snap}" 2>/dev/null || true
	if [ -z "${PR_PRIORITY_LANE_JQ_DEF:-}" ] || ! declare -F _pr_priority_lane_enabled >/dev/null 2>&1 || ! _pr_priority_lane_enabled; then
		echo "PRIORITY_LANE_HOLD outcome=disabled reason=lane_off" >&2
		review_sweep_priority_lane_hold_out false "" "${plh_file}"
		return 0
	fi
	_pr_priority_lane_settings
	plh_csv="$(printf '%s' "${plh_snapshot}" | jq -r '[.[]? | select(type == "object" and .priority_lane == true) | .number | tostring
		| select(test("^[1-9][0-9]*$"))] | unique_by(tonumber) | join(",")' 2>/dev/null || true)"
	[[ "${plh_csv}" =~ ^[1-9][0-9]*(,[1-9][0-9]*)*$ ]] || plh_csv=""
	# Issue #11418: the live merge-lease holders of the default branch, read
	# once per tick and only when they could start a hold. Fail-open.
	if [ -n "${plh_db}" ] && [ "${PRIORITY_LANE_MAX_DEFER_S:-0}" -gt 0 ] 2>/dev/null \
		&& [[ "${plh_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] && [[ "${plh_repo}" != *..* ]] \
		&& declare -F _pr_priority_lane_lease_holders_enabled >/dev/null 2>&1 \
		&& declare -F _pr_priority_lane_lease_holders >/dev/null 2>&1 \
		&& _pr_priority_lane_lease_holders_enabled; then
		if ! plh_holders="$(_pr_priority_lane_lease_holders "${plh_repo}" "${plh_db}" "${plh_lease_snap}")"; then
			plh_holders=""
			plh_lease_note=" holders=read_failed"
		fi
		[[ "${plh_holders}" =~ ^[1-9][0-9]*(,[1-9][0-9]*)*$ ]] || plh_holders=""
	fi
	if [ -z "${plh_csv}" ] && [ -z "${plh_holders}" ]; then
		echo "PRIORITY_LANE_HOLD outcome=none reason=no_priority_pr${plh_lease_note}" >&2
		review_sweep_priority_lane_hold_out false "" "${plh_file}"
		return 0
	fi
	if [ "${PRIORITY_LANE_MAX_DEFER_S:-0}" -le 0 ] 2>/dev/null; then
		echo "PRIORITY_LANE_HOLD outcome=disabled reason=max_defer_zero" >&2
		review_sweep_priority_lane_hold_out false "${plh_csv}" "${plh_file}"
		return 0
	fi
	if ! [[ "${plh_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || [[ "${plh_repo}" == *..* ]]; then
		echo "PRIORITY_LANE_HOLD outcome=read_failed reason=invalid_repo" >&2
		review_sweep_priority_lane_hold_out false "${plh_csv}" "${plh_file}"
		return 0
	fi
	# Union of the label / head-prefix priority PRs and the lease holders.
	plh_pressure_csv="$(printf '%s,%s\n' "${plh_csv}" "${plh_holders}" | tr ',' '\n' | grep -E '^[1-9][0-9]*$' | sort -un | paste -sd, -)"
	[[ "${plh_pressure_csv}" =~ ^[1-9][0-9]*(,[1-9][0-9]*)*$ ]] || plh_pressure_csv="${plh_csv}"
	plh_now="$(date -u +%s 2>/dev/null)" || plh_now=""
	[[ "${plh_now}" =~ ^[0-9]+$ ]] || plh_now=0
	if declare -F zombie_queued_cutoff_epoch >/dev/null 2>&1; then
		plh_cutoff="$(zombie_queued_cutoff_epoch 2>/dev/null || echo 0)"
	elif [[ "${ZOMBIE_RUN_MAX_QUEUED_HOURS:-24}" =~ ^0+$ ]]; then
		# As zombie_queued_cutoff_epoch: 0 hours turns the wedged filter off.
		plh_cutoff=0
	elif declare -F _merge_lease_wedged_queued_seconds >/dev/null 2>&1; then
		plh_cutoff=$(( plh_now - $(_merge_lease_wedged_queued_seconds 2>/dev/null || echo "${plh_now}") ))
	fi
	[[ "${plh_cutoff}" =~ ^[0-9]+$ ]] || plh_cutoff=0
	# `created` only narrows the listing; the jq filter stays authoritative.
	plh_upper="$(date -u -d "@$(( plh_now - PRIORITY_LANE_WAIT_S ))" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || true)"
	plh_lower="*"
	[ "${plh_cutoff}" -gt 0 ] && plh_lower="$(date -u -d "@${plh_cutoff}" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || echo '*')"
	plh_runs=""
	if [ "${plh_now}" -gt 0 ] && [ -n "${plh_upper}" ]; then
		if declare -F gh_api_retry >/dev/null 2>&1; then
			plh_runs="$(gh_api_retry --idempotent --paginate -X GET "repos/${plh_repo}/actions/runs" \
				-f status=queued -f per_page=100 -f "created=${plh_lower}..${plh_upper}" 2>/dev/null | jq -sc '.' 2>/dev/null || true)"
		else
			plh_runs="$(gh api --paginate -X GET "repos/${plh_repo}/actions/runs" \
				-f status=queued -f per_page=100 -f "created=${plh_lower}..${plh_upper}" 2>/dev/null | jq -sc '.' 2>/dev/null || true)"
		fi
	fi
	if ! printf '%s' "${plh_runs}" | jq -e 'length > 0 and all(.[]; type == "object" and (.workflow_runs | type) == "array")' >/dev/null 2>&1; then
		echo "PRIORITY_LANE_HOLD outcome=read_failed reason=runs_listing${plh_lease_note}" >&2
		review_sweep_priority_lane_hold_out false "${plh_csv}" "${plh_file}" "" "${plh_holders}"
		return 0
	fi
	plh_hit="$(_pr_priority_lane_pressure "${plh_runs}" "${plh_pressure_csv}" "${plh_cutoff}" "${plh_now}" "${plh_db}")"
	if [[ "${plh_hit}" =~ ^([1-9][0-9]*)\ ([0-9]+)(\ ([1-9][0-9]*))?$ ]]; then
		plh_hold=true
		plh_since="${BASH_REMATCH[4]}"
		# Issue #11418: name the holder when its queued run started the hold.
		case ",${plh_holders}," in
			*",${BASH_REMATCH[1]},"*) plh_holder_note=" holder=${BASH_REMATCH[1]}" ;;
		esac
		echo "PRIORITY_LANE_HOLD outcome=active pr=${BASH_REMATCH[1]} age_min=${BASH_REMATCH[2]}${plh_holder_note}${plh_lease_note}" >&2
	else
		echo "PRIORITY_LANE_HOLD outcome=none reason=no_queued_priority_run${plh_lease_note}" >&2
	fi
	review_sweep_priority_lane_hold_out "${plh_hold}" "${plh_csv}" "${plh_file}" "${plh_since}" "${plh_holders}"
	return 0
}

# review_sweep_priority_lane_hold_out <hold> <csv> <file> [<since_epoch>]
# [<holders csv>]:
# prints the hold line (`<hold> <csv|-> <since_epoch|->`) and writes the hold
# file (a failed write only loses the final-CI hold). <since_epoch> is when
# the hold started; the starvation cap is counted from it. A non-empty
# <holders csv> (issue #11418) adds a 4th field to the line and a
# `holders=<csv>` line to the file; without it both are as before.
review_sweep_priority_lane_hold_out()
{
	local plo_hold="${1:-false}" plo_csv="${2:-}" plo_since="${4:-}" plo_holders="${5:-}"
	[ -n "${plo_csv}" ] || plo_csv="-"
	[[ "${plo_since}" =~ ^[1-9][0-9]{0,11}$ ]] || plo_since="-"
	[[ "${plo_holders}" =~ ^[1-9][0-9]*(,[1-9][0-9]*)*$ ]] || plo_holders=""
	if [ -n "${3:-}" ]; then
		if [ -n "${plo_holders}" ]; then
			printf 'hold=%s\npriority=%s\nsince=%s\nholders=%s\n' "${plo_hold}" "${plo_csv}" "${plo_since}" "${plo_holders}" > "$3" 2>/dev/null || true
		else
			printf 'hold=%s\npriority=%s\nsince=%s\n' "${plo_hold}" "${plo_csv}" "${plo_since}" > "$3" 2>/dev/null || true
		fi
	fi
	if [ -n "${plo_holders}" ]; then
		echo "${plo_hold} ${plo_csv} ${plo_since} ${plo_holders}"
	else
		echo "${plo_hold} ${plo_csv} ${plo_since}"
	fi
}

review_sweep_judge_final_ci_wait()
{
	local jfw_repo="${1:-}" jfw_row="${2:-}" jfw_fields jfw_pr jfw_sha jfw_state
	_pr_verdict_wait_enabled || return 0
	declare -F review_sweep_final_ci_state >/dev/null 2>&1 || return 0
	jfw_fields="$(printf '%s' "${jfw_row}" | jq -r '
		select(type == "object"
			and (.head_gate_state | type) == "string" and .head_gate_state != "success"
			and .judge_merge_pending_state == "success" and .judge_merge_pending_reason == "final_ci"
			and .mergeable == "MERGEABLE")
		| "\(.number) \(.head_sha // "")"' 2>/dev/null | head -n1 || true)"
	[ -n "${jfw_fields}" ] || return 0
	read -r jfw_pr jfw_sha <<< "${jfw_fields}"
	[[ "${jfw_pr:-}" =~ ^[1-9][0-9]*$ ]] && [[ "${jfw_sha:-}" =~ ^[0-9a-f]{40}$ ]] || return 0
	jfw_state="$(review_sweep_final_ci_state "${jfw_repo}" "${jfw_sha}" ci.yml)"
	case "${jfw_state}" in
		none|in_flight)
			echo "RB_JUDGE_MERGE_WAIT pr=${jfw_pr} head=${jfw_sha} reason=final_ci_${jfw_state} source=sweep action=skip" >&2
			echo "skip ${jfw_state}"
			;;
		*)
			echo "RB_JUDGE_MERGE_WAIT pr=${jfw_pr} head=${jfw_sha} reason=final_ci_${jfw_state:-read_failed} source=sweep action=dispatch" >&2
			;;
	esac
	return 0
}

review_sweep_verdict_wait_reason()
{
	local vwr_row="${1:-}"
	printf '%s' "${vwr_row}" | jq -r --arg fcl "${FINAL_CI_MERGE_PENDING_LABEL:-ai:final-ci-merge-pending}" '
		select(type == "object" and .head_gate_state == "success" and .mergeable == "MERGEABLE")
		| if ((.labels // []) | index($fcl)) != null then "final_ci_merge_pending"
			elif (.auto_merge_enabled_at | type) == "string" then "auto_merge_waiting"
			else empty end' 2>/dev/null || true
	return 0
}

review_sweep_verdict_wait_alert()
{
	local vwa_repo="${1:-}" vwa_row="${2:-}" vwa_dry="${3:-false}" vwa_reason="${4:-}"
	local vwa_threshold vwa_fields vwa_pr vwa_sha vwa_base vwa_since vwa_alerted vwa_label vwa_now vwa_waited
	local vwa_blocker vwa_rc vwa_msg vwa_msg_id vwa_outcome
	local vwa_lease_snap="" vwa_lease_pr="" vwa_lease_held=true vwa_lease_rows=""
	vwa_threshold="$(_pr_verdict_wait_alert_hours)"
	[ "${vwa_threshold}" -gt 0 ] 2>/dev/null || return 0
	[[ "${vwa_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] && [[ "${vwa_repo}" != *..* ]] || return 0
	vwa_fields="$(printf '%s' "${vwa_row}" | jq -r --arg lw "${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait}" \
		--arg fcl "${FINAL_CI_MERGE_PENDING_LABEL:-ai:final-ci-merge-pending}" '
		def ep: if type == "string" then (try fromdateiso8601 catch null) else null end;
		select(type == "object")
		| (if .head_gate_state == "success" then
				([(.head_gate_created_at | ep), (.auto_merge_enabled_at | ep)] | map(select(. != null)) | min)
			elif .judge_merge_pending_state == "success" then (.judge_merge_pending_created_at | ep)
			else null end) as $since
		| ((.labels // []) | if index($lw) != null then "lease" elif index($fcl) != null then "final_ci" else "checks" end) as $kind
		| [(.number | tostring), (.head_sha // ""), (.base_ref // ""), (if $since == null then "" else ($since | floor | tostring) end),
			(if .verdict_wait_alerted == true then "true" else "false" end), $kind]
		# Empty fields become "-": read would merge adjacent tabs.
		| map(if . == "" then "-" else . end) | @tsv' 2>/dev/null || true)"
	[ -n "${vwa_fields}" ] || return 0
	IFS=$'\t' read -r vwa_pr vwa_sha vwa_base vwa_since vwa_alerted vwa_label <<< "${vwa_fields}"
	# A stale final-CI label on an auto-merge wait: name the ruleset blocker.
	if [ "${vwa_reason}" = "auto_merge_waiting" ] && [ "${vwa_label}" = "final_ci" ]; then
		vwa_label=checks
	fi
	# A final CI run the sweep saw queued or running is the blocker (no ruleset
	# reads); a lease waiter keeps the holder lookup.
	if [ "${vwa_reason}" = "final_ci_in_flight" ] && [ "${vwa_label}" != "lease" ]; then
		vwa_label=final_ci
	fi
	[[ "${vwa_pr}" =~ ^[1-9][0-9]*$ ]] && [[ "${vwa_sha}" =~ ^[0-9a-f]{40}$ ]] || return 0
	[[ "${vwa_since}" =~ ^[0-9]+$ ]] || return 0
	[ "${vwa_base}" != "-" ] || vwa_base=""
	[ "${vwa_alerted}" = "true" ] && return 0
	vwa_now="$(date -u +%s 2>/dev/null || echo 0)"
	[[ "${vwa_now}" =~ ^[0-9]+$ ]] && [ "${vwa_now}" -gt 0 ] || return 0
	vwa_waited=$(( (vwa_now - vwa_since) / 3600 ))
	[ $(( vwa_now - vwa_since )) -ge $(( vwa_threshold * 3600 )) ] || return 0
	# No sender: no blocker reads either, so an unconfigured repo pays nothing
	# per tick (the marker is never posted, so this path repeats each tick).
	if [ "${vwa_dry}" != "true" ] && { ! declare -F tg_send_msg >/dev/null 2>&1 \
		|| ! declare -F tg_alert_configured >/dev/null 2>&1 || ! tg_alert_configured WARNING; }; then
		echo "VERDICT_WAIT_ALERT pr=${vwa_pr} head=${vwa_sha} waited_hours=${vwa_waited} threshold_hours=${vwa_threshold} blocker=not_read outcome=telegram_unconfigured"
		return 0
	fi
	case "${vwa_label}" in
		lease)
			vwa_blocker="merge lease (holder unknown)"
			if [ -n "${vwa_base}" ] && [ -n "${REVIEW_SWEEP_VERDICT_WAIT_LEASE_HOLDER[${vwa_base}]+set}" ]; then
				vwa_blocker="${REVIEW_SWEEP_VERDICT_WAIT_LEASE_HOLDER[${vwa_base}]}"
			elif [ -n "${vwa_base}" ] && { vwa_lease_snap="$(review_sweep_lease_snapshot_read "${vwa_base}" 2>/dev/null)" \
				|| declare -F _merge_lease_read >/dev/null 2>&1; }; then
				vwa_rc=0
				# Issue #11418: reuse the priority-lane hold's read of this base
				# this tick (one lease read per base per tick); else read it.
				if [ -n "${vwa_lease_snap}" ]; then
					read -r vwa_rc vwa_lease_pr vwa_lease_held vwa_lease_rows <<< "${vwa_lease_snap}"
					[ "${vwa_lease_pr}" != "-" ] || vwa_lease_pr=""
					[ "${vwa_lease_rows}" != "-" ] || vwa_lease_rows=""
				else
					PR_CHECKS_REPOSITORY="${vwa_repo}" _merge_lease_read "${vwa_base}" >/dev/null 2>&1 || vwa_rc=$?
					if [ "${vwa_rc}" -eq 0 ]; then
						vwa_lease_pr="${MERGE_LEASE_PR:-}"
						if declare -F _merge_lease_is_held >/dev/null 2>&1 && ! _merge_lease_is_held 2>/dev/null; then
							vwa_lease_held=false
						fi
						vwa_lease_rows="$(printf '%s\n' "${MERGE_LEASE_HOLDER_ROWS:-}" | awk 'NF && $1 ~ /^[1-9][0-9]*$/ { print $1 }' | paste -sd, -)"
					fi
				fi
				if [ "${vwa_rc}" -eq 0 ] && [[ "${vwa_lease_pr}" =~ ^[1-9][0-9]*$ ]]; then
					vwa_blocker="merge lease held by PR #${vwa_lease_pr}"
					# Issue #11342: a released or expired record keeps its last
					# pr=, so name a holder only for a live lease.
					if [ "${vwa_lease_held}" != "true" ]; then
						vwa_blocker="merge lease queue (no holder)"
					else
						# §14: the calls checked first are the lease ref and commit
						# reads (_merge_lease_read) and this alert's input row; neither
						# carries the holder PR's state. This one read runs only past
						# the threshold and Telegram gates, at most once per base per
						# run (REVIEW_SWEEP_VERDICT_WAIT_LEASE_HOLDER). Fail-open: a
						# failed read keeps the held-by text.
						local -a vwa_get=(gh api)
						local vwa_holder_state=""
						if declare -F _safe_gh_jq >/dev/null 2>&1; then
							vwa_get=(_safe_gh_jq)
							declare -F gh_retry >/dev/null 2>&1 && vwa_get=(gh_retry _safe_gh_jq)
						fi
						vwa_holder_state="$("${vwa_get[@]}" "repos/${vwa_repo}/pulls/${vwa_lease_pr}" 2>/dev/null \
							| jq -r 'if type == "object" then ((.state // "") | tostring | ascii_downcase) else "" end' 2>/dev/null | tail -n1)" || vwa_holder_state=""
						if [ -n "${vwa_holder_state}" ] && [ "${vwa_holder_state}" != "open" ]; then
							vwa_blocker="merge lease queue (no holder)"
							# With 2+ live holders a merged primary must not hide an
							# open one (as _merge_lease_gate_multi): read the next live
							# row only, so at most one more GET per base per run.
							# Fail-open: a failed read names that live row.
							local vwa_next_pr=""
							if [[ "${vwa_lease_rows}" == *,* ]]; then
								vwa_next_pr="$(printf '%s\n' "${vwa_lease_rows}" | tr ',' '\n' | awk -v p="${vwa_lease_pr}" 'NF && $1 != p { print $1; exit }')"
							fi
							if [[ "${vwa_next_pr}" =~ ^[1-9][0-9]*$ ]]; then
								vwa_holder_state="$("${vwa_get[@]}" "repos/${vwa_repo}/pulls/${vwa_next_pr}" 2>/dev/null \
									| jq -r 'if type == "object" then ((.state // "") | tostring | ascii_downcase) else "" end' 2>/dev/null | tail -n1)" || vwa_holder_state=""
								if [ -z "${vwa_holder_state}" ] || [ "${vwa_holder_state}" = "open" ]; then
									vwa_blocker="merge lease held by PR #${vwa_next_pr}"
								fi
							fi
						fi
					fi
				elif [ "${vwa_rc}" -eq 2 ]; then
					vwa_blocker="merge lease (no lease record)"
				fi
				REVIEW_SWEEP_VERDICT_WAIT_LEASE_HOLDER["${vwa_base}"]="${vwa_blocker}"
			fi
			;;
		final_ci) vwa_blocker="final CI queued or running" ;;
		*)
			vwa_blocker="unknown"
			if [ -n "${vwa_base}" ] && declare -F _pr_ruleset_required_check_blockers >/dev/null 2>&1; then
				vwa_rc=0
				PR_CHECKS_REPOSITORY="${vwa_repo}" _pr_ruleset_required_check_blockers "${vwa_sha}" "${vwa_base}" >/dev/null 2>&1 || vwa_rc=$?
				case "${vwa_rc}" in
					0) vwa_blocker="no ruleset blocker found" ;;
					1) vwa_blocker="${PR_RULESET_BLOCKERS_SUMMARY:-unknown}" ;;
					2) vwa_blocker="ruleset read failed" ;;
				esac
			fi
			;;
	esac
	vwa_blocker="$(printf '%s' "${vwa_blocker}" | tr -d '\r\n' | cut -c1-200)"
	vwa_outcome=""
	if [ "${vwa_dry}" = "true" ]; then
		vwa_outcome=dry_run
	else
		vwa_msg="Verdict-wait: PR #${vwa_pr} (head ${vwa_sha:0:8}) has had a verdict for ${vwa_waited}h (threshold ${vwa_threshold}h) without merging. Blocker: ${vwa_blocker}."$'\n'"PR: https://github.com/${vwa_repo}/pull/${vwa_pr}"
		# tg_send_msg always returns 0; a message id is the delivery proof.
		vwa_msg_id="$(tg_send_msg "${vwa_msg}" "WARNING" 2>/dev/null || true)"
		if [ -n "${vwa_msg_id}" ]; then
			# The once-per-head marker, read back by the next tick's query.
			# Retried (gh_retry when loaded, else up to 3 plain attempts): a lost
			# marker would re-send the alert on the next tick.
			local -a vwa_post=(gh)
			local vwa_try
			declare -F gh_retry >/dev/null 2>&1 && vwa_post=(gh_retry gh)
			vwa_outcome=marker_failed
			for vwa_try in 1 2 3; do
				if "${vwa_post[@]}" api -X POST "repos/${vwa_repo}/statuses/${vwa_sha}" -f state=success \
					-f "context=ai-review/verdict-wait-alert" \
					-f "description=Verdict-wait alert sent (waited ${vwa_waited}h)" >/dev/null 2>&1; then
					vwa_outcome=sent
					break
				fi
				if [ "${vwa_post[0]}" = "gh_retry" ] || [ "${vwa_try}" -ge 3 ]; then
					break
				fi
				sleep "${vwa_try}"
			done
		else
			vwa_outcome=not_delivered
		fi
	fi
	echo "VERDICT_WAIT_ALERT pr=${vwa_pr} head=${vwa_sha} waited_hours=${vwa_waited} threshold_hours=${vwa_threshold} blocker=${vwa_blocker} outcome=${vwa_outcome}"
	return 0
}
