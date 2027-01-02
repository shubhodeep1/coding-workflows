#!/usr/bin/env bash
# Review sweep safety net for the final CI run (cut-ci-runner-time Phase 4,
# docs/plans/cut-ci-runner-time-plan.md, Refs #9528).
#
# The full CI suite runs once per PR head, dispatched when review finishes
# with that head (`_pr_ensure_final_ci` in scripts/pr_checks_lib.sh, called
# from the review workflow). A head whose review posted `ai-review/head-gate`
# success but whose review run never reached that call (it left the
# auto-merge step early, or the dispatch failed) would otherwise never get
# CI and never merge. Every sweep tick this script finds such heads among
# the open non-draft PRs and hands each to `_pr_ensure_final_ci`.
#
# Env:
#   REVIEW_FINAL_CI_WORKFLOW  workflow file to ensure (empty = off; the
#                             script then makes no API call)
#   REPOSITORY                owner/repo
#   FINAL_CI_SWEEP_PR_SNAPSHOT  the sweep's open-PR snapshot (JSON array of
#                             {number, head_ref, head_sha}), written by
#                             "Enumerate open PRs and dispatch internal-review.yml"
#   FINAL_CI_SWEEP_MAX_PER_TICK  candidates checked per tick (default 10, 1-50)
#   HEAD_REF_FILTER, DRY_RUN  the sweep's dispatch inputs
#   FINAL_CI_SWEEP_HELPERS_DIR  directory holding gh_helpers.sh and
#                             pr_checks_lib.sh (default: this script's dir)
# API budget (§15): one `GET actions/workflows/<file>/runs?per_page=100`
# listing per tick, matched locally against the snapshot's head SHAs (the
# snapshot itself is the sweep's existing PR read; it carries no commit
# statuses). Then, for at most FINAL_CI_SWEEP_MAX_PER_TICK heads with no run
# in that listing: one `GET commits/<sha>/status` (ai-review/head-gate), and,
# for a head whose gate is success, `_pr_ensure_final_ci` (one head-SHA runs
# read, at most one dispatch). orchestrator/project-* heads are skipped:
# their push CI run already covers them.
# Snapshot rows that carry `head_gate_state` (written by
# scripts/review_sweep_head_gate.sh in the enumerate step, one GraphQL read
# per 100 PRs) need no status read: a known non-success head is counted as
# gate_not_success without spending the cap, and known-success heads are
# checked first. Before this, the cap went to gate-pending heads in PR order
# and starved approved heads further down (2026-11-17 08:30: candidates=42
# checked=10 gate_not_success=10 ensured=0). Rows without the field (the
# GraphQL read failed) are read one by one after the known-success heads, as
# before.
# ci/final already success (issue #10489, the review gate's activation-log
# fast path posts it with no CI run): a row whose `ci_final_state` (same
# GraphQL read) is `success` logs `REVIEW_FINAL_CI pr=<n> head=<sha>
# outcome=exists reason=status_success` and is skipped before the cap is
# spent. A row without the field takes the ci/final state from the same
# per-head `commits/<sha>/status` response as its head-gate state (no second
# call) and is skipped the same way.
# Judge final-CI wait (issue #11092): a head the review-blocked judge marked
# as waiting for final CI (ai-review/judge-merge-pending success whose
# description says `waiting for final CI`; the snapshot's
# `judge_merge_pending_reason` is `final_ci`) counts as gate success here, so
# its final CI is ensured even though the judge posts ai-review/head-gate only
# right before its merge. A row without the snapshot fields reads the same
# mark from the same combined `commits/<sha>/status` response (no extra
# call). `_pr_ensure_final_ci` re-runs its wiring-behind check every tick, so
# a head held as ci_wiring_behind is retried on the next sweep.
# Failed delta run under review: a head whose only verdict is a failed
# `[delta]` run was handed back to review (scripts/review_final_ci_failed.sh).
# While the enumerate step's snapshot (FINAL_CI_SWEEP_ACTIVE_REVIEW_RUNS) lists
# a review/autofix run of the PR, no full run is dispatched: it would test a
# head the review is about to replace. The head logs `REVIEW_FINAL_CI ...
# outcome=deferred reason=delta_failed_review_in_flight` and spends no cap. A
# failed delta run that has dropped off the tick's 100-run listing is found by
# the head-SHA read made just before `_pr_ensure_final_ci` (only while a review
# is in flight; the read is handed to the helper, so no call is added) and is
# deferred the same way, after a slot is spent. A missing or incomplete
# snapshot, or a failed head-SHA read, keeps the full run.
# Fail-open: a failed listing or status read skips that PR this tick.
# Logs: one `REVIEW_FINAL_CI_SWEEP outcome=... ` summary line, plus the
# helper's `REVIEW_FINAL_CI` lines.
# Both `outcome=done` summary lines (this pass and the base-sync pass) end
# with `api_calls=<n|unknown>` (issue #12505): the `v1 cmd=` lines the gh
# call counter shim logged during that pass (_fci_gh_call_count), `unknown`
# when the counter is off, its log is unreadable, or the count went down.
# Rotation (issue #12216). The cap used to go to the same newest PRs every
# tick (the snapshot lists newest first), so with ~50 approved heads the
# older ones were never reached; a head answered only `merge_lease_held` /
# `ci_wiring_behind` still spent its slot and was asked again next tick.
# The non-priority heads whose gate is known as success, and separately the
# non-priority heads whose gate still needs a read (or is known non-success),
# are each walked from offset `(slot * cap) mod n`, wrapping around, where
# `slot` is the current 30-minute slot (epoch / 1800, read once through
# review_final_ci_sweep_now_epoch) and `n` is that group's size. Only a
# group larger than the cap rotates; priority heads keep coming first in
# snapshot order, and the order between groups is unchanged. An unreadable
# or invalid clock means slot 0, offset 0 (the old order). The done line's
# `rotate_offset=<k>` field (just before the trailing `api_calls=`) is the
# known-success group's offset (0 when it does not rotate). No API call and no stored state.
#
# Base sync after a failed final CI run (final-CI self-heal, 2026-11-17).
# A head whose only verdict is a failed CI run never gets another one:
# `_pr_ensure_final_ci` answers `exists failure`, and the review/autofix
# hand-back (scripts/review_final_ci_failed.sh) makes no edit when the failure
# is not in the PR's diff. In practice those failures came from the base: a
# head many commits behind runs its own stale ci.yml (the dispatched workflow
# file is the head branch's), an old base still fires the retired
# `pull_request` trigger (no hand-back at all), or the run tested a merge ref
# GitHub had not refreshed after the base fixed the failure (#9454, #9562,
# #9602, #9614, #9621). So, for an open non-draft head outside
# orchestrator/project-* whose completed runs of the workflow are all failures
# (any event; no success, none in flight; a failed sync-quick run alone does
# not count), whose newest failure finished at least
# FINAL_CI_SWEEP_BASE_SYNC_MIN_AGE_MINUTES ago (the hand-back's review gets
# the first chance), that has no queued, pending or running review/autofix
# run in the enumerate step's snapshot (FINAL_CI_SWEEP_ACTIVE_REVIEW_RUNS; a
# missing or incomplete snapshot waits too: a branch update would race that
# run's push), and whose newest `ai-review/head-gate` status is success and
# was posted by the token's own login (the marker below lets the update skip
# the reviewers, so a status any status writer could post does not count),
# the sweep:
#   1. skips unless the head is behind its base (`_pr_base_freshness` outcome
#      clean or overlap; fresh means a base sync cannot help);
#   2. skips while the base's newest completed push run of the workflow failed
#      (main, stable and orchestrator/project-* have push CI; other bases such
#      as ai/issue-<n> have none and are synced anyway), so a red base is
#      fixed on the base first;
#   3. skips once FINAL_CI_SWEEP_BASE_SYNC_MAX sweep syncs exist on the PR;
#   4. updates the branch bound to the head (`_pr_base_sync_for_fresh_ci`),
#      verifies GitHub's merge commit, posts the `ai:merge-base-sync:v1`
#      marker (so the synchronize review only waits for CI, as for a merge-path
#      update; the marker also carries `<!-- ai:final-ci-base-sync:v1 pr=<n> -->`
#      for the cap) and dispatches the new head's final CI run
#      (`_pr_base_sync_dispatch_final_ci`).
# The new head carries the base's tree and its ci.yml, so its final run tests
# the current combination, and a red result goes back to review as usual.
# Env: FINAL_CI_SWEEP_BASE_SYNC_ENABLED (default true; true/1/yes/on),
# FINAL_CI_SWEEP_BASE_SYNC_MIN_AGE_MINUTES (default 30, 0-1440),
# FINAL_CI_SWEEP_BASE_SYNC_MAX (default 3, 0-20; 0 turns syncing off),
# FINAL_CI_SWEEP_ACTIVE_REVIEW_RUNS (file the enumerate step writes). At most
# FINAL_CI_SWEEP_MAX_PER_TICK candidates per tick reach an API call, oldest
# failure first; one skipped by the age or in-flight check is not counted.
# API budget (§15), per counted candidate, in this order and stopping at the
# first skip: one `user` plus one paginated comments read
# (`_pr_base_sync_count`: the cap and the trusted login), one
# `commits/<sha>/statuses?per_page=100` read (the combined `status` read of
# the no-run pass carries no creator), `_pr_base_freshness` (one `pulls/<n>`,
# one compare, one paginated PR-files read), for a push-CI base one
# `runs?branch=<base>&status=completed` read (push and scheduled runs kept
# on the client, issue #10156) only when the tick's listing holds no
# completed push or scheduled run of that base (cached per base for the tick), then the
# update-branch PUT and the existing observe / marker / dispatch calls. A
# failed read skips the PR this tick.
# Log: `REVIEW_FINAL_CI_BASE_SYNC pr=<n> head=<sha> outcome=synced|skipped|failed|dry_run reason=<token>`
# (skip reasons include gate_untrusted and review_in_flight).
#
# Priority lane (issue #10048; helpers in scripts/pr_checks_lib.sh). With
# PRIORITY_LANE_ENABLED on, snapshot rows marked `priority_lane: true` (a
# verified linked-issue priority label, written by
# scripts/review_sweep_head_gate.sh) are checked first (known gate-success
# priority heads, then priority heads whose gate still needs a read), so the
# per-tick cap reaches them first. The hold file
# FINAL_CI_SWEEP_PRIORITY_LANE_FILE (written by the enumerate step; lines
# `hold=true|false`, `priority=<csv>|-` and optional `since=<epoch>|-`, when
# the hold started; missing or malformed = no hold)
# says whether a priority PR's run has been queued past
# PRIORITY_LANE_WAIT_MINUTES; while it does, the final-CI ensure and the
# base sync of every other head wait (_pr_priority_lane_decide, at most
# PRIORITY_LANE_MAX_DEFER_MINUTES from the hold start, or from the PR's
# updated_at when the file has no `since=`). A head deferred this way spends
# no FINAL_CI_SWEEP_MAX_PER_TICK slot and no status read, and the base-sync pass also takes
# priority heads first. No API call.
# Log: `PRIORITY_LANE pr=<n> outcome=... surface=final_ci`; the summary lines
# gain `deferred_priority_lane=<n>`.
# Lease holders (issue #11418): the hold file may carry a 4th line,
# `holders=<csv>`, the default branch's live merge-lease holders (written
# only when there are any). Any other line still rejects the whole file.
# With PRIORITY_LANE_LEASE_HOLDERS_ENABLED on (default true) each listed head
# that is not a priority head is passed to _pr_priority_lane_decide as
# `holder`: never deferred, logged `outcome=exempt reason=lease_holder`. Its
# order among the other heads is unchanged. No API call.
# While the hold is active, a non-priority head whose gate the snapshot
# does not know yet is decided before its status read. A `deferred` head is
# not read this tick, so `deferred_priority_lane` can count a head whose gate
# is not success. A `released` head is not counted there; it goes on to the
# status read and, if its gate is not success, is counted in
# `gate_not_success`. The two counters never count the same head in one tick.
# Dispatch decisions are unaffected.
#
# Merge queue controller stand-down (issue #12389; Refs #12239). With
# MERGE_CONTROLLER_MODE `on` only, a candidate (actor final_ci_sweep) or a
# base-sync candidate (actor final_ci_sweep_base_sync) that _mc_owns
# (scripts/pr_checks_lib.sh) says the controller owns logs
# `MERGE_CONTROLLER_STANDDOWN actor=<name> pr=<n>` and is skipped before any
# write, status read or per-tick cap slot. Base and head repository come from
# the snapshot row; the controller record is read once per process. Off and
# shadow make no extra call.
#
# Loop vital signs. After the base-sync pass, the tick prints one
# `PIPELINE_LOOP_VITALS ...` line (scripts/pipeline_loop_vitals.py: pull
# requests in flight against PIPELINE_WIP_CAP, issues waiting for a slot,
# final CI and review runs and merges in the window). It reuses the runs
# listing and the PR snapshot and adds three reads. It is skipped on a tick
# that returned before the base-sync pass, and never changes the step result.
#
# Stale workflow file (issue #10093). scripts/review_final_ci_failed.sh posts
# `<!-- ai:final-ci-stale-workflow:v1 pr=<n> head=<sha> -->` instead of a
# hand-back when the head's final run was cut off at a job time limit while
# the base's ci.yml differs. The same comments read (`_pr_base_sync_count
# <pr> <sha>`) finds that marker, so it costs no extra call; a head that
# also carries its `ai:final-ci-failed:v1` marker was already handed back and
# counts as unmarked. A marked head
# that is behind goes through the sync above unchanged (counted against
# FINAL_CI_SWEEP_BASE_SYNC_MAX). A marked head that cannot be synced is
# handed back to review on a terminal skip (max_syncs, up_to_date,
# freshness_disabled, gate_failure|error|absent|untrusted,
# update_branch_refused, which is how a conflicting update surfaces, or
# FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED=false at sweep time, reason
# stale_workflow_sync_disabled): the sweep runs the default-branch
# scripts/review_final_ci_failed.sh with the stale and infra switches off
# (its PR read, failed-marker check, marker POST and review dispatch; the
# failed marker caps it at one hand-back per head) and appends
# ` stale_workflow=handed_back` to the candidate's log line
# (` stale_workflow=dry_run` under DRY_RUN, which runs nothing). Transient
# skips (too_recent, review_in_flight, sync_count_unknown, gate_pending,
# gate_unknown, other freshness outcomes, base_red) retry on a later tick.
# With FINAL_CI_SWEEP_BASE_SYNC_MAX=0 (reason cap_zero) or
# FINAL_CI_SWEEP_BASE_SYNC_ENABLED off (reason base_sync_disabled, after the
# `outcome=disabled` line) nothing is synced, but each failed candidate still
# gets the comments read (counted against the per-tick cap) so a marked head
# is handed back: a branch's older ci.yml does not pass those switches to the
# deferral. A hand-back whose script did not log `outcome=redispatched` or
# `outcome=already_reported` appends ` stale_workflow=hand_back_failed`; the
# head retries next tick unless the script already posted its
# `ai:final-ci-failed:v1` marker (dispatch_failed), after which a push or
# stall recovery re-runs review.
# Failure inherited from a red base. scripts/review_final_ci_failed.sh posts
# `<!-- ai:final-ci-inherited:v1 pr=<n> head=<sha> base_run=<id> -->` instead
# of a hand-back when the head's final run failed only on tests the base's
# own red CI run fails too. The same comments read finds it
# (PR_BASE_SYNC_INHERITED_MARKED). Such a head follows the stale-workflow
# rules above (synced when behind a green base; handed back on a terminal
# skip, with FINAL_CI_INHERITED_FAILURE_ENABLED=false passed to the script so
# it cannot defer again), with one difference: `up_to_date` while the base is
# still red is not terminal. It logs `skipped base_red ... inherited=waiting`
# and retries, because the commit that fixes the base will move it.
# Env: FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED (default true; `false` or any
# other value hands a marked head back), plus what the hand-back script
# reads (FINAL_CI_FAILED_REDISPATCH_ENABLED, ALLOW_WORKFLOW_EDITS).

set -uo pipefail

FINAL_CI_SWEEP_SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

# `review_final_ci_sweep_mc_owned <pr> <head sha> <gate state|-> <actor>`
# (issue #12389): 0 (and one MERGE_CONTROLLER_STANDDOWN line) when the merge
# queue controller owns the head; 1 otherwise, always 1 outside mode `on`.
review_final_ci_sweep_mc_owned()
{
	local fci_mc_row fci_mc_base fci_mc_repo fci_mc_gate="${3:--}"
	declare -F _mc_owns_enabled >/dev/null 2>&1 && declare -F _mc_owns >/dev/null 2>&1 && _mc_owns_enabled || return 1
	[[ "${1:-}" =~ ^[1-9][0-9]{0,9}$ ]] || return 1
	[ "${fci_mc_gate}" = "success" ] || fci_mc_gate="-"
	fci_mc_row="$(jq -c --argjson n "$1" '[.[]? | select(type == "object" and .number == $n)][0] // {}' "${FINAL_CI_SWEEP_PR_SNAPSHOT:-/dev/null}" 2>/dev/null)" || return 1
	fci_mc_base="$(jq -r '.base_ref // .base // ""' <<< "${fci_mc_row}" 2>/dev/null)" || return 1
	fci_mc_repo="$(jq -r '.head_repo // "-" | if . == "" then "-" else . end' <<< "${fci_mc_row}" 2>/dev/null)" || return 1
	_mc_owns "${fci_mc_base}" "${fci_mc_repo}" "${fci_mc_gate}" - "$1" "${2:-}" || return 1
	echo "MERGE_CONTROLLER_STANDDOWN actor=${4:-final_ci_sweep} pr=$1"
	return 0
}

review_final_ci_sweep_base_sync_log()
{
	echo "REVIEW_FINAL_CI_BASE_SYNC pr=${1:-?} head=${2:-?} outcome=$3 reason=$4${5:+ $5}"
}

# `review_final_ci_sweep_base_ci_red <base ref>`: returns 0 when the base has
# push CI and its newest completed push or scheduled run of the workflow that
# reports a result failed (failure, timed_out, startup_failure, ...), 1 otherwise (issue #10156: main's push runs are a
# delta suite and its full suite runs on a schedule, so a red scheduled run is
# a red base) (green, no push CI, or unknown: an unreadable
# base result does not block the sync). Reads the tick's listing first
# (FINAL_CI_SWEEP_LISTING_FILE), then at most one runs read per base, cached
# in FINAL_CI_SWEEP_BASE_STATE for the tick. Runs are ordered by completion
# (`updated_at`, then `created_at`): push and scheduled runs sit in separate
# concurrency groups and overlap, so a later-created delta push that finished
# first must not hide a scheduled full run that finished red after it.
# A red run (any conclusion other than success; cancelled, skipped, neutral
# and empty ones report no result and are dropped) stays the result until a
# green run started after it finished (`run_started_at`, else `created_at`,
# >= the red run's `updated_at`; a re-run, `run_attempt` > 1, counts from
# `created_at`, since a partial re-run reuses its first attempt's delta
# selection): a delta push that chose its base before that
# red run finished cannot vouch for the tree it found broken, while a push
# that queued in `ci-push-<ref>` behind the red run starts, and reads its
# base, only after it.
declare -A FINAL_CI_SWEEP_BASE_STATE=()
review_final_ci_sweep_base_ci_red()
{
	local base="$1" state="" base_runs=""
	local base_red_wins_jq='sort_by([(.updated_at // .created_at // ""), (.created_at // "")]) as $done
		| ([$done[] | select((.conclusion // "") != "success")] | last) as $red
		| if $red != null and ([$done[] | select(.conclusion == "success" and ((if ((.run_attempt // 1) | type == "number" and . <= 1) then (.run_started_at // .created_at // "") else (.created_at // "") end) >= ($red.updated_at // $red.created_at // "")))] | length) == 0
		  then "failure" else ($done | last | (.conclusion // "")) end'
	case "${base}" in
		main|stable|orchestrator/project-*) ;;
		*) return 1 ;;
	esac
	if [ -n "${FINAL_CI_SWEEP_BASE_STATE[${base}]+x}" ]; then
		state="${FINAL_CI_SWEEP_BASE_STATE[${base}]}"
	else
		state="$(jq -r --arg base "${base}" '
			[.workflow_runs[]? | select(type == "object")
				| select(((.event // "") | IN("push", "schedule")) and (.head_branch // "") == $base and (.status // "") == "completed")
				| select((.conclusion // "") | IN("cancelled", "skipped", "neutral", "") | not)]
			| '"${base_red_wins_jq}" "${FINAL_CI_SWEEP_LISTING_FILE}" 2>/dev/null | tail -n1)"
		if [ -z "${state}" ]; then
			base_runs="$(gh_retry _safe_gh_jq "repos/${REPOSITORY}/actions/workflows/${REVIEW_FINAL_CI_WORKFLOW}/runs?branch=${base}&status=completed&per_page=10" 2>/dev/null || echo "")"
			state="$(printf '%s' "${base_runs}" | jq -r '
				[.workflow_runs[]? | select(type == "object") | select((.event // "") | IN("push", "schedule"))
					| select((.conclusion // "") | IN("cancelled", "skipped", "neutral", "") | not)]
				| '"${base_red_wins_jq}" 2>/dev/null | tail -n1)"
		fi
		FINAL_CI_SWEEP_BASE_STATE["${base}"]="${state:-unknown}"
		state="${state:-unknown}"
	fi
	[ "${state}" = "failure" ]
}

# `review_final_ci_sweep_active_review <pr> <head ref>`: returns 0 when the
# enumerate step's snapshot (FINAL_CI_SWEEP_ACTIVE_REVIEW_RUNS) lists a queued,
# pending or running internal-review.yml / review_autofix.yml run for the PR
# (keyed by head ref or `pr:<n>`, as the dispatch skip reads it), or when the
# snapshot is missing or incomplete: a branch update would race the push that
# run may make, so the sync waits. Returns 1 only for a complete snapshot
# with no such run. No API call.
review_final_ci_sweep_active_review()
{
	local number="$1" ref="$2" snapshot="${FINAL_CI_SWEEP_ACTIVE_REVIEW_RUNS:-}"
	[ -n "${snapshot}" ] && [ -f "${snapshot}" ] || return 0
	grep -qx "incomplete" "${snapshot}" && return 0
	awk -v a="internal-review.yml:${ref}" -v b="review_autofix.yml:${ref}" \
		-v c="internal-review.yml:pr:${number}" -v d="review_autofix.yml:pr:${number}" '
		($1 == a || $1 == b || $1 == c || $1 == d) && ($2 + 0) > 0 { found = 1 }
		END { exit found ? 0 : 1 }' "${snapshot}"
}

# `review_final_ci_sweep_delta_failed_in_review <pr> <head sha> <head ref>
# <workflow file> <listing json>`: returns 0 when the head's final-CI decision
# over the tick's listing is `dispatch delta_failed` and a complete snapshot
# lists a review/autofix run of the PR. scripts/review_final_ci_failed.sh sends
# such a head back to review without a full run, "because it would fail the same
# way"; the full run is meant for a head that round leaves unchanged, and the
# round ensures it itself when it ends (or the next tick does). A delta-foreign
# `rerun` verdict at attempt 1 (issue #10925) is not handed back: its failed-jobs
# re-run is sent from _pr_ensure_final_ci, so it waits the same way, until the
# review ends or the merge-lease eligibility check sends it. Any doubt (no
# snapshot, an incomplete one, a staged library without the shared rule)
# returns 1 and keeps the full run. No API call.
review_final_ci_sweep_delta_failed_in_review()
{
	local dfr_pr="$1" dfr_sha="$2" dfr_ref="$3" dfr_wf="$4" dfr_listing="$5" dfr_decision=""
	local dfr_snapshot="${FINAL_CI_SWEEP_ACTIVE_REVIEW_RUNS:-}"
	[ -n "${PR_FINAL_CI_JQ_DECISION_DEF:-}" ] && [ -n "${dfr_snapshot}" ] && [ -f "${dfr_snapshot}" ] || return 1
	grep -qx "incomplete" "${dfr_snapshot}" && return 1
	review_final_ci_sweep_active_review "${dfr_pr}" "${dfr_ref}" || return 1
	dfr_decision="$(printf '%s' "${dfr_listing}" | jq -r --arg path ".github/workflows/${dfr_wf}" --arg sha "${dfr_sha}" \
		'.workflow_runs |= [.[]? | if type == "object" and ((.path // "") == "") then . + {path: $path} else . end]
		| '"${PR_FINAL_CI_JQ_DECISION_DEF}"' _pr_final_ci_decision' 2>/dev/null | tail -n1)"
	[ "${dfr_decision}" = "dispatch delta_failed" ]
}

# `review_final_ci_sweep_delta_failed_head_read <pr> <head sha> <head ref>
# <workflow file>`: the page guard above sees only the tick's 100-run listing,
# so a failed `[delta]` run that has dropped off that page is not found there,
# while _pr_ensure_final_ci's own head-SHA read would find it and dispatch the
# full run. When a complete snapshot lists a review/autofix run of the PR, this
# makes that same head-SHA read here and returns 0 when it answers
# `dispatch delta_failed`. The read is kept in FINAL_CI_SWEEP_HEAD_RUNS and
# handed to _pr_ensure_final_ci as PR_FINAL_CI_RUNS_JSON, so no call is added.
# No snapshot, an incomplete one, no review in flight or a failed read returns
# 1 with FINAL_CI_SWEEP_HEAD_RUNS empty (the helper then reads by itself and
# the full run is kept).
review_final_ci_sweep_delta_failed_head_read()
{
	local dfh_pr="$1" dfh_sha="$2" dfh_ref="$3" dfh_wf="$4" dfh_runs=""
	local dfh_snapshot="${FINAL_CI_SWEEP_ACTIVE_REVIEW_RUNS:-}"
	FINAL_CI_SWEEP_HEAD_RUNS=""
	[ -n "${PR_FINAL_CI_JQ_DECISION_DEF:-}" ] && [ -n "${dfh_snapshot}" ] && [ -f "${dfh_snapshot}" ] || return 1
	grep -qx "incomplete" "${dfh_snapshot}" && return 1
	review_final_ci_sweep_active_review "${dfh_pr}" "${dfh_ref}" || return 1
	dfh_runs="$(gh_retry _safe_gh_jq "repos/${REPOSITORY}/actions/workflows/${dfh_wf}/runs?head_sha=${dfh_sha}&per_page=20" 2>/dev/null || echo "")"
	printf '%s' "${dfh_runs}" | jq -e 'type == "object" and (.workflow_runs | type) == "array"' >/dev/null 2>&1 || return 1
	FINAL_CI_SWEEP_HEAD_RUNS="${dfh_runs}"
	review_final_ci_sweep_delta_failed_in_review "${dfh_pr}" "${dfh_sha}" "${dfh_ref}" "${dfh_wf}" "${dfh_runs}"
}

# FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED at sweep time (issue #10093): returns
# 0 when on (unset, empty or `true`); `false` is off; anything else is off
# with a warning (the value is never echoed).
review_final_ci_sweep_stale_sync_enabled()
{
	case "$(printf '%s' "${FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')" in
		''|true) return 0 ;;
		false) return 1 ;;
		*)
			echo "::warning::FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED has an unrecognised value; stale-workflow heads are handed back to review. Use true or false."
			return 1
			;;
	esac
}

# `review_final_ci_sweep_stale_hand_back <pr> <head sha>` (issue #10093):
# hands a stale-workflow-marked head back to review through the
# default-branch scripts/review_final_ci_failed.sh, with the stale and infra
# switches off so it cannot defer again. Sets FINAL_CI_SWEEP_STALE_NOTE to
# the suffix the caller appends to its REVIEW_FINAL_CI_BASE_SYNC line.
review_final_ci_sweep_stale_hand_back()
{
	local hand_back_dir="${FINAL_CI_SWEEP_HELPERS_DIR:-${FINAL_CI_SWEEP_SCRIPT_DIR}}"
	if [ "${DRY_RUN:-false}" = "true" ]; then
		FINAL_CI_SWEEP_STALE_NOTE=" stale_workflow=dry_run"
		return 0
	fi
	local hand_back_out
	hand_back_out="$(PR_NUMBER="$1" PR_HEAD_SHA="$2" FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED=false \
		FINAL_CI_INHERITED_FAILURE_ENABLED=false \
		FINAL_CI_FAILED_INFRA_RERUN_ENABLED=false FINAL_CI_FAILED_SYNC_QUICK=false \
		timeout 120 bash "${hand_back_dir}/review_final_ci_failed.sh")" || true
	[ -z "${hand_back_out}" ] || printf '%s\n' "${hand_back_out}"
	# Only a hand-back that dispatched (or found one already reported) counts;
	# anything else logs `hand_back_failed`. read_failed, marker_failed,
	# disabled and a timeout before the failed-marker POST leave the head
	# marked, so it retries next tick. dispatch_failed (and a timeout after
	# that POST) already posted `ai:final-ci-failed:v1`, so the head counts as
	# unmarked from then on and waits for a push or stall recovery, as on the
	# normal hand-back path; superseded means the PR head moved and the new
	# head gets its own final run.
	if grep -Eq "^REVIEW_FINAL_CI_FAILED pr=$1 head=$2 outcome=(redispatched|already_reported)( |\$)" <<<"${hand_back_out}"; then
		FINAL_CI_SWEEP_STALE_NOTE=" stale_workflow=handed_back"
	else
		FINAL_CI_SWEEP_STALE_NOTE=" stale_workflow=hand_back_failed"
	fi
	return 0
}

# `review_final_ci_sweep_base_sync <pr> <head sha> <head ref> <failed at>`:
# one candidate of the base-sync pass (see the header). The checks that need
# no API call come first; returns 2 when it stopped there, so the caller does
# not count the candidate against the per-tick cap, and 0 otherwise.
review_final_ci_sweep_base_sync()
{
	local number="$1" sha="$2" ref="$3" failed_at="$4"
	local min_age="${FINAL_CI_SWEEP_BASE_SYNC_MIN_AGE_MINUTES:-30}" sync_cap="${FINAL_CI_SWEEP_BASE_SYNC_MAX:-3}"
	local failed_epoch now_epoch base_ref sync_done sync_max gate stale_marked=""
	# Set by the caller when FINAL_CI_SWEEP_BASE_SYNC_ENABLED is off (issue #10093).
	local sync_off="${FINAL_CI_SWEEP_BASE_SYNC_OFF:-}"
	FINAL_CI_SWEEP_STALE_NOTE=""
	{ [[ "${min_age}" =~ ^[0-9]{1,4}$ ]] && [ "$((10#${min_age}))" -le 1440 ]; } || min_age=30
	min_age=$((10#${min_age}))
	{ [[ "${sync_cap}" =~ ^[0-9]{1,2}$ ]] && [ "$((10#${sync_cap}))" -le 20 ]; } || sync_cap=3
	sync_cap=$((10#${sync_cap}))
	# A zero cap no longer stops before the comments read: a head already
	# carrying the stale-workflow marker must still be handed back (issue #10093).
	if [ "${sync_cap}" -eq 0 ] && [ -z "${sync_off}" ]; then
		sync_off="cap_zero"
	fi
	# GNU date reads "" and "-" as today's midnight, so only an ISO timestamp counts.
	if ! [[ "${failed_at}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z$ ]] || ! failed_epoch="$(date -u -d "${failed_at}" +%s 2>/dev/null)"; then
		review_final_ci_sweep_base_sync_log "${number}" "${sha}" skipped failed_at_unknown
		return 2
	fi
	now_epoch="$(date -u +%s)"
	if [ $(( now_epoch - failed_epoch )) -lt $(( min_age * 60 )) ]; then
		review_final_ci_sweep_base_sync_log "${number}" "${sha}" skipped too_recent "failed_at=${failed_at} min_age_minutes=${min_age}"
		return 2
	fi
	if review_final_ci_sweep_active_review "${number}" "${ref}"; then
		review_final_ci_sweep_base_sync_log "${number}" "${sha}" skipped review_in_flight "head_ref=${ref}"
		return 2
	fi
	# Issue #12389: an owned head is left to the merge queue controller.
	if review_final_ci_sweep_mc_owned "${number}" "${sha}" - final_ci_sweep_base_sync; then
		return 2
	fi
	if ! _pr_base_sync_count "${number}" "${sha}" || ! [[ "${PR_BASE_SYNC_FINAL_CI_COUNT:-}" =~ ^[0-9]+$ ]] || [ -z "${PR_BASE_SYNC_LOGIN:-}" ]; then
		review_final_ci_sweep_base_sync_log "${number}" "${sha}" skipped sync_count_unknown
		return 0
	fi
	# Issue #10093: a head whose final run was cut off under an old ci.yml.
	stale_marked="${PR_BASE_SYNC_STALE_WORKFLOW_MARKED:-false}"
	local inherited_marked="${PR_BASE_SYNC_INHERITED_MARKED:-false}"
	if [ -n "${sync_off}" ]; then
		# Syncing is off (cap 0 or base sync disabled): never sync, but hand a
		# stale-workflow-marked head back to review.
		{ [ "${stale_marked}" = "true" ] || [ "${inherited_marked}" = "true" ]; } && review_final_ci_sweep_stale_hand_back "${number}" "${sha}"
		review_final_ci_sweep_base_sync_log "${number}" "${sha}" skipped "${sync_off}" "${FINAL_CI_SWEEP_STALE_NOTE# }"
		return 0
	fi
	if [ "${stale_marked}" = "true" ] && ! review_final_ci_sweep_stale_sync_enabled; then
		review_final_ci_sweep_stale_hand_back "${number}" "${sha}"
		review_final_ci_sweep_base_sync_log "${number}" "${sha}" skipped stale_workflow_sync_disabled "${FINAL_CI_SWEEP_STALE_NOTE# }"
		return 0
	fi
	# From here on, a head whose final run failed only on tests the base's red
	# CI fails too is handed back on the same terminal skips as a
	# stale-workflow head, so it is never stranded; while the base is still
	# red it waits instead (the `fresh` branch below).
	[ "${inherited_marked}" = "true" ] && stale_marked="true"
	if [ "${PR_BASE_SYNC_FINAL_CI_COUNT}" -ge "${sync_cap}" ]; then
		[ "${stale_marked}" = "true" ] && review_final_ci_sweep_stale_hand_back "${number}" "${sha}"
		review_final_ci_sweep_base_sync_log "${number}" "${sha}" skipped max_syncs "syncs=${PR_BASE_SYNC_FINAL_CI_COUNT} max=${sync_cap}${FINAL_CI_SWEEP_STALE_NOTE}"
		return 0
	fi
	# The gate status authorizes the reviewer skip the marker grants, so only
	# the pipeline's own status counts (a principal that can merely write
	# commit statuses cannot vouch for a head; same rule as the gate-supersede
	# check in scripts/pr_checks_lib.sh). Newest ai-review/head-gate status
	# first; anything else is `untrusted`.
	gate="$(gh_retry _safe_gh_jq "repos/${REPOSITORY}/commits/${sha}/statuses?per_page=100" 2>/dev/null \
		| jq -r --arg login "${PR_BASE_SYNC_LOGIN}" '
			if type == "array" then
				([.[] | select(type == "object" and (.context // "") == "ai-review/head-gate")] | first) as $s
				| if $s == null then "absent"
				  elif (($s.creator.login // "") != $login) then "untrusted"
				  else ($s.state // "unknown") end
			else "unknown" end' 2>/dev/null | tail -n1)"
	if [ "${gate}" != "success" ]; then
		case "${gate}" in
			failure|error|absent|untrusted)
				[ "${stale_marked}" = "true" ] && review_final_ci_sweep_stale_hand_back "${number}" "${sha}"
				;;
		esac
		review_final_ci_sweep_base_sync_log "${number}" "${sha}" skipped "gate_${gate:-unknown}" "${FINAL_CI_SWEEP_STALE_NOTE# }"
		return 0
	fi
	_pr_base_freshness "${number}" "${sha}" "" >/dev/null
	case "${PR_BASE_FRESHNESS_OUTCOME:-unknown}" in
		clean|overlap) ;;
		fresh)
			# An inherited failure on a head that already carries the base tip
			# waits for the base's fix: the fix moves the base, the head falls
			# behind, and the sync below runs once the base is green.
			if [ "${inherited_marked}" = "true" ] && review_final_ci_sweep_base_ci_red "${PR_BASE_FRESHNESS_BASE_REF:-}"; then
				review_final_ci_sweep_base_sync_log "${number}" "${sha}" skipped base_red "base=${PR_BASE_FRESHNESS_BASE_REF:-} behind_by=0 inherited=waiting"
				return 0
			fi
			[ "${stale_marked}" = "true" ] && review_final_ci_sweep_stale_hand_back "${number}" "${sha}"
			review_final_ci_sweep_base_sync_log "${number}" "${sha}" skipped up_to_date "${FINAL_CI_SWEEP_STALE_NOTE# }"
			return 0
			;;
		*)
			[ "${stale_marked}" = "true" ] && [ "${PR_BASE_FRESHNESS_OUTCOME:-unknown}" = "disabled" ] \
				&& review_final_ci_sweep_stale_hand_back "${number}" "${sha}"
			review_final_ci_sweep_base_sync_log "${number}" "${sha}" skipped "freshness_${PR_BASE_FRESHNESS_OUTCOME:-unknown}" "detail=${PR_BASE_FRESHNESS_LAST_REASON:-none}${FINAL_CI_SWEEP_STALE_NOTE}"
			return 0
			;;
	esac
	base_ref="${PR_BASE_FRESHNESS_BASE_REF:-}"
	if review_final_ci_sweep_base_ci_red "${base_ref}"; then
		review_final_ci_sweep_base_sync_log "${number}" "${sha}" skipped base_red "base=${base_ref} behind_by=${PR_BASE_FRESHNESS_BEHIND_BY:-?}"
		return 0
	fi
	if [ "${DRY_RUN:-false}" = "true" ]; then
		review_final_ci_sweep_base_sync_log "${number}" "${sha}" dry_run behind "base=${base_ref} behind_by=${PR_BASE_FRESHNESS_BEHIND_BY:-?}"
		return 0
	fi
	if ! _pr_base_sync_for_fresh_ci "${number}" "${sha}"; then
		[ "${stale_marked}" = "true" ] && review_final_ci_sweep_stale_hand_back "${number}" "${sha}"
		review_final_ci_sweep_base_sync_log "${number}" "${sha}" failed update_branch_refused "base=${base_ref}${FINAL_CI_SWEEP_STALE_NOTE}"
		return 0
	fi
	sync_done="${PR_BASE_SYNC_COUNT:-0}"
	sync_max="${MERGE_BASE_FRESHNESS_MAX_SYNCS:-2}"
	[[ "${sync_max}" =~ ^[0-9]$ ]] || sync_max=2
	if _pr_base_sync_observe_update_commit "${number}" "${sha}" "${base_ref}"; then
		# The backticks are Markdown code spans, not command substitution.
		# shellcheck disable=SC2016
		PR_BASE_SYNC_MARKER_LEAD="$(printf 'The final CI run on this head failed and `%s` has gained %s commit(s) since, so the branch now carries the current base and the final CI run tests that combination. <!-- ai:final-ci-base-sync:v1 pr=%s -->' \
			"${base_ref}" "${PR_BASE_FRESHNESS_BEHIND_BY:-?}" "${number}")" \
			_pr_base_sync_marker_post "${number}" "${sha}" "$(( sync_done + 1 ))" "${sync_max}" "${PR_BASE_SYNC_BASE_SHA}" "${PR_BASE_SYNC_MERGE_SHA}"
		_pr_base_sync_dispatch_final_ci "${number}" "${sha}" "${PR_BASE_SYNC_MERGE_SHA}"
		review_final_ci_sweep_base_sync_log "${number}" "${sha}" synced behind "base=${base_ref} behind_by=${PR_BASE_FRESHNESS_BEHIND_BY:-?} merge=${PR_BASE_SYNC_MERGE_SHA}"
	else
		# No verified update commit, no marker: the synchronize run reviews the
		# new head normally and the final CI run follows that review.
		review_final_ci_sweep_base_sync_log "${number}" "${sha}" synced unverified_update "base=${base_ref} observe=${PR_BASE_SYNC_OBSERVE_REASON:-unknown}"
	fi
	return 0
}

# `review_final_ci_sweep_now_epoch`: the rotation's single clock read
# (issue #12216). Tests source this script and redefine it.
review_final_ci_sweep_now_epoch()
{
	date -u +%s 2>/dev/null
}

# `review_final_ci_sweep_rotate_slot`: prints the current 30-minute slot
# (epoch / 1800), or 0 when the clock is empty, unreadable or not a plain
# integer (offset 0, the old order). Always returns 0.
review_final_ci_sweep_rotate_slot()
{
	local fci_rot_epoch
	fci_rot_epoch="$(review_final_ci_sweep_now_epoch 2>/dev/null || true)"
	if [[ "${fci_rot_epoch}" =~ ^[0-9]{1,12}$ ]]; then
		echo "$(( 10#${fci_rot_epoch} / 1800 ))"
	else
		echo 0
	fi
	return 0
}

# `_fci_gh_call_count` (issue #12505): prints how many gh calls the gh call
# counter shim (scripts/gh_call_counter/gh) has logged so far, i.e. the
# number of lines beginning `v1 cmd=` in its log (same path expression as
# the shim; `v1pages` lines are not counted). Prints `unknown` when
# GH_CALL_COUNTER_ENABLED is `false` or the log is not a readable regular
# file. Diagnostic only: reads a local file, no API call. Always returns 0.
_fci_gh_call_count()
{
	local fci_gcc_log="${GH_CALL_COUNTER_LOG:-${RUNNER_TEMP:-${TMPDIR:-/tmp}}/gh_call_counter.log}" fci_gcc_n=""
	if [ "${GH_CALL_COUNTER_ENABLED:-true}" = "false" ] || [ ! -f "${fci_gcc_log}" ] || [ ! -r "${fci_gcc_log}" ]; then
		echo unknown
		return 0
	fi
	# grep -c exits 1 on no match but still prints 0.
	fci_gcc_n="$(grep -c '^v1 cmd=' "${fci_gcc_log}" 2>/dev/null)" || true
	if [[ "${fci_gcc_n}" =~ ^[0-9]+$ ]]; then
		echo "${fci_gcc_n}"
	else
		echo unknown
	fi
	return 0
}

# `_fci_gh_call_delta <before> <after>` (issue #12505): prints after - before
# when both are plain counts and the difference is not negative, else
# `unknown` (a count was unknown, or the log was cut short mid-pass).
# Always returns 0.
_fci_gh_call_delta()
{
	local fci_gcc_before="${1:-}" fci_gcc_after="${2:-}"
	if [[ "${fci_gcc_before}" =~ ^[0-9]{1,12}$ ]] && [[ "${fci_gcc_after}" =~ ^[0-9]{1,12}$ ]] \
		&& [ "$((10#${fci_gcc_after}))" -ge "$((10#${fci_gcc_before}))" ]; then
		echo "$(( 10#${fci_gcc_after} - 10#${fci_gcc_before} ))"
	else
		echo unknown
	fi
	return 0
}

review_final_ci_sweep_main()
{
	local helpers_dir wf max listing candidates count checked=0 ensured=0 skipped_gate=0 number sha ref state known_state fci_known_ci_final
	local base_sync_switch base_sync_queue="" failed_candidates base_sync_checked=0 failed_at
	# Priority lane (issue #10048; header).
	local fci_lane_on=false fci_lane_hold=false fci_lane_deferred=0 fci_lane_rows="" fci_lane_n fci_lane_p fci_lane_u
	local fci_lane_since="" fci_lane_done fci_lane_sorted fci_lane_first fci_lane_rest fci_lane_qline
	local fci_lane_holders=""
	# Rotation (issue #12216; header).
	local fci_rot_slot=0 fci_rot_offset=0 fci_rot_meta=""
	local -A fci_lane_prio=() fci_lane_updated=()
	# Per-pass gh call counts (issue #12505; diagnostic only).
	local fci_gh_calls_main_start="unknown" fci_gh_calls_base_start="unknown"
	wf="${REVIEW_FINAL_CI_WORKFLOW:-}"
	if [ -z "${wf}" ]; then
		echo "REVIEW_FINAL_CI_SWEEP outcome=disabled"
		return 0
	fi
	if ! [[ "${wf}" =~ ^[A-Za-z0-9._-]+\.ya?ml$ ]] || ! [[ "${REPOSITORY:-}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] \
		|| [[ "${REPOSITORY}" == *..* ]]; then
		echo "::warning::REVIEW_FINAL_CI_SWEEP outcome=invalid_input (workflow or repository is not usable)"
		return 0
	fi
	if [ ! -s "${FINAL_CI_SWEEP_PR_SNAPSHOT:-}" ]; then
		echo "REVIEW_FINAL_CI_SWEEP outcome=skip reason=no_snapshot"
		return 0
	fi
	# Issue #12505: the gh calls this pass makes, from the gh call counter log
	# (diagnostic `api_calls=` field on the summary line; no API call).
	fci_gh_calls_main_start="$(_fci_gh_call_count)"
	max="${FINAL_CI_SWEEP_MAX_PER_TICK:-10}"
	{ [[ "${max}" =~ ^[0-9]{1,2}$ ]] && [ "$((10#${max}))" -ge 1 ] && [ "$((10#${max}))" -le 50 ]; } || max=10
	max=$((10#${max}))
	fci_rot_slot="$(review_final_ci_sweep_rotate_slot)"
	[[ "${fci_rot_slot}" =~ ^[0-9]{1,12}$ ]] || fci_rot_slot=0

	helpers_dir="${FINAL_CI_SWEEP_HELPERS_DIR:-${FINAL_CI_SWEEP_SCRIPT_DIR}}"
	# shellcheck source=/dev/null
	source "${helpers_dir}/gh_helpers.sh" 2>/dev/null || true
	type gh_retry >/dev/null 2>&1 || gh_retry() { "$@"; }
	type _safe_gh_jq >/dev/null 2>&1 || _safe_gh_jq() { gh api "$@"; }
	# shellcheck source=/dev/null
	source "${helpers_dir}/pr_checks_lib.sh" 2>/dev/null || true
	if ! type _pr_ensure_final_ci >/dev/null 2>&1; then
		echo "::warning::REVIEW_FINAL_CI_SWEEP outcome=skip reason=helper_missing"
		return 0
	fi

	if declare -F _pr_priority_lane_enabled >/dev/null 2>&1 && declare -F _pr_priority_lane_decide >/dev/null 2>&1 \
		&& _pr_priority_lane_enabled; then
		fci_lane_on=true
		if [ -n "${FINAL_CI_SWEEP_PRIORITY_LANE_FILE:-}" ] && [ -f "${FINAL_CI_SWEEP_PRIORITY_LANE_FILE}" ] \
			&& grep -qx 'hold=true' "${FINAL_CI_SWEEP_PRIORITY_LANE_FILE}" 2>/dev/null \
			&& grep -Eqx 'priority=([1-9][0-9]*(,[1-9][0-9]*)*|-)' "${FINAL_CI_SWEEP_PRIORITY_LANE_FILE}" 2>/dev/null \
			&& ! grep -Evqx 'hold=(true|false)|priority=([1-9][0-9]*(,[1-9][0-9]*)*|-)|since=([1-9][0-9]{0,11}|-)|holders=([1-9][0-9]{0,9}(,[1-9][0-9]{0,9})*)' "${FINAL_CI_SWEEP_PRIORITY_LANE_FILE}" 2>/dev/null; then
			fci_lane_hold=true
			# When the hold started (the starvation-cap origin); absent or `-`:
			# the cap is counted from each PR's updated_at.
			fci_lane_since="$(grep -Ex 'since=[1-9][0-9]{0,11}' "${FINAL_CI_SWEEP_PRIORITY_LANE_FILE}" 2>/dev/null | head -n1 | cut -d= -f2)"
			# Issue #11418: the live merge-lease holders are exempt from the hold.
			if declare -F _pr_priority_lane_lease_holders_enabled >/dev/null 2>&1 && _pr_priority_lane_lease_holders_enabled; then
				fci_lane_holders="$(grep -Ex 'holders=[1-9][0-9]{0,9}(,[1-9][0-9]{0,9})*' "${FINAL_CI_SWEEP_PRIORITY_LANE_FILE}" 2>/dev/null | head -n1 | cut -d= -f2)"
			fi
		fi
		fci_lane_rows="$(jq -r '.[]? | select(type == "object" and ((.number | tostring) | test("^[1-9][0-9]*$")))
			| "\(.number) \(if .priority_lane == true then "true" else "false" end) \((.updated_at // "") | tostring | if test("^[0-9T:.Z-]+$") then . else "-" end | if . == "" then "-" else . end)"' \
			"${FINAL_CI_SWEEP_PR_SNAPSHOT}" 2>/dev/null || true)"
		while read -r fci_lane_n fci_lane_p fci_lane_u; do
			[[ "${fci_lane_n:-}" =~ ^[1-9][0-9]*$ ]] || continue
			fci_lane_prio["${fci_lane_n}"]="${fci_lane_p}"
			fci_lane_updated["${fci_lane_n}"]="${fci_lane_u}"
		done <<< "${fci_lane_rows}"
		# A holder that is not a label priority PR passes `holder` to
		# _pr_priority_lane_decide; only `true` orders a head first.
		while read -r fci_lane_n; do
			[[ "${fci_lane_n:-}" =~ ^[1-9][0-9]*$ ]] || continue
			[ "${fci_lane_prio[${fci_lane_n}]:-false}" = "true" ] || fci_lane_prio["${fci_lane_n}"]="holder"
		done <<< "$(printf '%s' "${fci_lane_holders}" | tr ',' '\n')"
	fi

	listing="$(gh_retry _safe_gh_jq "repos/${REPOSITORY}/actions/workflows/${wf}/runs?per_page=100" 2>/dev/null || echo "")"
	if ! printf '%s' "${listing}" | jq -e 'type == "object" and (.workflow_runs | type) == "array"' >/dev/null 2>&1; then
		echo "REVIEW_FINAL_CI_SWEEP outcome=skip reason=listing_failed"
		return 0
	fi
	# Candidates: snapshot heads with no run of the workflow in the listing
	# (a run that is only cancelled / timed out / startup_failure does not
	# count), outside orchestrator/project-*, matching HEAD_REF_FILTER.
	# Issue #12275 (Refs #12239): a head counts as covered only when the
	# shared rule (PR_FINAL_CI_JQ_DECISION_DEF, as _pr_ensure_final_ci reads
	# it) answers `exists ...`, so a head whose only failed run is a
	# `[delta]` or `[sync-quick]` run is a candidate and gets its full suite.
	# The listing is this workflow's own, so a run with no `path` is given the
	# workflow's path before the rule (which filters on it) is applied. A
	# staged library without the def keeps the inline rule below.
	local fci_covered_jq
	if [ -n "${PR_FINAL_CI_JQ_DECISION_DEF:-}" ]; then
		# jq program, not shell expansion.
		# shellcheck disable=SC2016
		fci_covered_jq='($listing[0] | .workflow_runs |= [.[]? | if type == "object" and ((.path // "") == "") then . + {path: $path} else . end]) as $l
		| ([$l.workflow_runs[] | select(type == "object") | (.head_sha // "") | select(type == "string" and test("^[0-9a-f]{40}$"))] | unique
			| map(select(. as $sha | ($l | '"${PR_FINAL_CI_JQ_DECISION_DEF}"' _pr_final_ci_decision) | startswith("exists "))))'
	else
		# jq program, not shell expansion.
		# shellcheck disable=SC2016
		fci_covered_jq='([$listing[0].workflow_runs[]
			| select((.status // "") != "completed" or ((.conclusion // "") | IN("success", "failure")))
			| .head_sha] | unique)'
	fi
	# Rotation (issue #12216): the non-priority groups start at
	# (slot * cap) mod n when larger than the cap. The first output line is
	# `rotate_offset <k>`, removed below before the rows are counted.
	candidates="$(jq -r --slurpfile listing <(printf '%s' "${listing}") --arg filter "${HEAD_REF_FILTER:-}" --argjson lane_on "${fci_lane_on}" \
		--argjson rot_slot "${fci_rot_slot}" --argjson rot_max "${max}" --arg path ".github/workflows/${wf}" '
		def fci_rotate_offset: if length > $rot_max then (($rot_slot * $rot_max) % length) else 0 end;
		def fci_rotate: fci_rotate_offset as $o | .[$o:] + .[:$o];
		'"${fci_covered_jq}"' as $covered
		| [.[] | select(type == "object")
			| select(((.number | tostring) | test("^[1-9][0-9]*$")) and ((.head_sha // "") | test("^[0-9a-f]{40}$")))
			| select(((.head_ref // "") | startswith("orchestrator/project-")) | not)
			| select($filter == "" or ((.head_ref // "") | contains($filter)))
			| select(.head_sha as $s | ($covered | index($s)) == null)
			# Issue #11092: the review-blocked judge decided merge and marked the
			# head as waiting for final CI (judge-merge-pending, reason final_ci):
			# the head counts as approved here, so its final CI is ensured.
			| (if (.head_gate_state // "") != "success" and .judge_merge_pending_state == "success"
					and .judge_merge_pending_reason == "final_ci" then {head_gate_state: "success"} else {} end) as $judge_wait
			| . + {known_gate: ((. + $judge_wait).head_gate_state // "unknown" | if type == "string" and test("^[a-z]{1,16}$") then . else "unknown" end),
				known_ci_final: (.ci_final_state // "unknown" | if type == "string" and test("^[a-z]{1,16}$") then . else "unknown" end)}]
		| if $lane_on then
			# Priority heads whose gate still needs a read come before other
			# heads too (issue #10048), so a non-priority head cannot take the
			# tick slot first; known non-success heads cost no slot anywhere.
			map(select(.known_gate == "success" and .priority_lane != true)) as $known_rest
			| {offset: ($known_rest | fci_rotate_offset),
				rows: (map(select(.known_gate == "success" and .priority_lane == true))
					+ map(select(.known_gate != "success" and .priority_lane == true))
					+ ($known_rest | fci_rotate)
					+ (map(select(.known_gate != "success" and .priority_lane != true)) | fci_rotate))}
		else
			map(select(.known_gate == "success")) as $known_all
			| {offset: ($known_all | fci_rotate_offset),
				rows: (($known_all | fci_rotate) + (map(select(.known_gate != "success")) | fci_rotate))}
		end
		| "rotate_offset \(.offset)",
			(.rows[] | "\(.number) \(.head_sha) \(.known_gate) \(.known_ci_final) \(.head_ref // "")")' "${FINAL_CI_SWEEP_PR_SNAPSHOT}" 2>/dev/null || true)"
	# Strip the rotation meta line (parameter expansion, no grep pipe).
	fci_rot_meta="${candidates%%$'\n'*}"
	if [[ "${fci_rot_meta}" =~ ^rotate_offset\ ([0-9]+)$ ]]; then
		fci_rot_offset="${BASH_REMATCH[1]}"
		if [ "${fci_rot_meta}" = "${candidates}" ]; then
			candidates=""
		else
			candidates="${candidates#*$'\n'}"
		fi
	fi
	count=0
	[ -n "${candidates}" ] && count="$(printf '%s\n' "${candidates}" | grep -c .)"
	while read -r number sha known_state fci_known_ci_final ref; do
		[ -n "${number:-}" ] || continue
		# Issue #10489: ci/final already success on this head (activation-log
		# fast path): nothing to dispatch, no read, no cap spent.
		if [ "${fci_known_ci_final:-unknown}" = "success" ]; then
			echo "REVIEW_FINAL_CI pr=${number} head=${sha} outcome=exists reason=status_success"
			# Still counted in gate_not_success when its head-gate is known
			# and not success, so that summary field keeps its meaning.
			if [ "${known_state:-unknown}" != "unknown" ] && [ "${known_state}" != "success" ]; then
				skipped_gate=$((skipped_gate + 1))
			fi
			continue
		fi
		# Known from the snapshot and not success: no read, no cap spent.
		if [ "${known_state:-unknown}" != "unknown" ] && [ "${known_state}" != "success" ]; then
			skipped_gate=$((skipped_gate + 1))
			continue
		fi
		# Issue #12389: an owned head is left to the merge queue controller
		# (no read, no cap spent, no dispatch).
		if review_final_ci_sweep_mc_owned "${number}" "${sha}" "${known_state:-unknown}" final_ci_sweep; then
			continue
		fi
		# A failed delta run already went back to review: no full run while
		# that review is in flight (no read, no cap spent).
		if review_final_ci_sweep_delta_failed_in_review "${number}" "${sha}" "${ref}" "${wf}" "${listing}"; then
			echo "REVIEW_FINAL_CI pr=${number} head=${sha} outcome=deferred reason=delta_failed_review_in_flight"
			continue
		fi
		# Priority lane (issue #10048): a non-priority head (gate known as
		# success, or still to be read) is held back before the cap check and
		# the status read, so a deferred head spends neither a slot nor a read
		# and a later head past the cap is still reached this tick. Only while
		# a slot is left, so a `released` line always means the head is
		# checked now.
		fci_lane_done=false
		if [ "${fci_lane_on}" = "true" ] \
			&& [ "${fci_lane_prio[${number}]:-false}" != "true" ] && [ "${checked}" -lt "${max}" ]; then
			fci_lane_done=true
			if ! _pr_priority_lane_decide final_ci "${number}" \
				"${fci_lane_prio[${number}]:-false}" "${fci_lane_hold}" "${fci_lane_updated[${number}]:-}" "" "${fci_lane_since}"; then
				fci_lane_deferred=$((fci_lane_deferred + 1))
				continue
			fi
		fi
		[ "${checked}" -lt "${max}" ] || continue
		checked=$((checked + 1))
		if [ "${known_state}" = "success" ]; then
			state="success"
		else
			# One read gives both the head-gate and the ci/final state (#10489).
			state="$(gh_retry _safe_gh_jq "repos/${REPOSITORY}/commits/${sha}/status" \
				--jq '(([.statuses[]? | select(.context == "ai-review/head-gate") | .state] | first // "absent") as $g
					| if $g != "success" and any(.statuses[]?; .context == "ai-review/judge-merge-pending" and .state == "success"
						and ((.description // "") | tostring | contains("waiting for final CI"))) then "success" else $g end)
					+ " " + ([.statuses[]? | select(.context == "ci/final") | .state] | first // "absent")' 2>/dev/null || echo "unknown unknown")"
			read -r state fci_known_ci_final _ <<< "${state:-unknown unknown}"
			if [ "${fci_known_ci_final:-}" = "success" ]; then
				echo "REVIEW_FINAL_CI pr=${number} head=${sha} outcome=exists reason=status_success"
				if [ "${state}" != "success" ]; then
					skipped_gate=$((skipped_gate + 1))
				fi
				continue
			fi
		fi
		if [ "${state}" != "success" ]; then
			skipped_gate=$((skipped_gate + 1))
			continue
		fi
		# Priority lane (issue #10048): a priority head logs `first` here,
		# once its gate is read as success (other heads were decided above).
		if [ "${fci_lane_on}" = "true" ] && [ "${fci_lane_done}" != "true" ] && ! _pr_priority_lane_decide final_ci "${number}" \
			"${fci_lane_prio[${number}]:-false}" "${fci_lane_hold}" "${fci_lane_updated[${number}]:-}" "" "${fci_lane_since}"; then
			fci_lane_deferred=$((fci_lane_deferred + 1))
			continue
		fi
		if [ "${DRY_RUN:-false}" = "true" ]; then
			echo "REVIEW_FINAL_CI pr=${number} head=${sha} outcome=dry_run"
			continue
		fi
		# A failed delta run outside the tick's listing, with a review in
		# flight: the head-SHA read finds it here (the slot is spent, as for
		# any read) and the read is handed to the helper (no extra call).
		if review_final_ci_sweep_delta_failed_head_read "${number}" "${sha}" "${ref}" "${wf}"; then
			echo "REVIEW_FINAL_CI pr=${number} head=${sha} outcome=deferred reason=delta_failed_review_in_flight"
			continue
		fi
		PR_FINAL_CI_RUNS_JSON="${FINAL_CI_SWEEP_HEAD_RUNS:-}" _pr_ensure_final_ci "${REPOSITORY}" "${number}" "${sha}" "${ref}" || true
		ensured=$((ensured + 1))
		# An older failed run outside the tick's listing (e.g. a retired
		# `pull_request` run): the head-SHA read above just found it.
		if [ "${PR_FINAL_CI_OUTCOME:-}" = "exists" ] && [ "${PR_FINAL_CI_REASON:-}" = "failure" ]; then
			base_sync_queue+="${number} ${sha} ${ref:--} ${PR_FINAL_CI_FAILED_AT:--}"$'\n'
		fi
	done <<< "${candidates}"
	echo "REVIEW_FINAL_CI_SWEEP outcome=done candidates=${count} checked=${checked} gate_not_success=${skipped_gate} ensured=${ensured} cap=${max} deferred_priority_lane=${fci_lane_deferred} rotate_offset=${fci_rot_offset} api_calls=$(_fci_gh_call_delta "${fci_gh_calls_main_start}" "$(_fci_gh_call_count)")"
	fci_gh_calls_base_start="$(_fci_gh_call_count)"

	# Base-sync pass (header: "Base sync after a failed final CI run").
	base_sync_switch="$(printf '%s' "${FINAL_CI_SWEEP_BASE_SYNC_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
	FINAL_CI_SWEEP_BASE_SYNC_OFF=""
	case "${base_sync_switch}" in
		true|1|yes|on) ;;
		*)
			echo "REVIEW_FINAL_CI_SWEEP_BASE_SYNC outcome=disabled"
			# Issue #10093: no sync, but the pass still visits failed heads so a
			# stale-workflow-marked one is handed back to review (an older
			# branch's ci.yml lacks this switch, so its marker can still appear).
			FINAL_CI_SWEEP_BASE_SYNC_OFF="base_sync_disabled"
			;;
	esac
	# Heads the listing already covers whose completed runs are all failures:
	# no run in flight, no success, at least one failed full (not sync-quick) run.
	failed_candidates="$(jq -r --slurpfile listing <(printf '%s' "${listing}") --arg filter "${HEAD_REF_FILTER:-}" --arg path ".github/workflows/${wf}" '
		[$listing[0].workflow_runs[]? | select(type == "object")
			| select(((.path // "") | split("@") | .[0]) == $path)] as $runs
		| [.[] | select(type == "object")
			| select(((.number | tostring) | test("^[1-9][0-9]*$")) and ((.head_sha // "") | test("^[0-9a-f]{40}$")))
			| select(((.head_ref // "") | startswith("orchestrator/project-")) | not)
			| select($filter == "" or ((.head_ref // "") | contains($filter)))
			| . as $pr
			| [$runs[] | select((.head_sha // "") == $pr.head_sha)] as $mine
			| select(($mine | length) > 0)
			| select(all($mine[]; (.status // "") == "completed"))
			| select(any($mine[]; (.conclusion // "") == "success") | not)
			| ([$mine[] | select((.conclusion // "") == "failure" and (((.display_title // "") | (endswith(" [sync-quick]") or endswith(" [delta]"))) | not)) | (.updated_at // "")]
				| map(select(test("^[0-9]{4}-"))) | max) as $failed_at
			| select($failed_at != null)
			| "\(.number) \(.head_sha) \(.head_ref // "-") \($failed_at)"]
		| .[]' "${FINAL_CI_SWEEP_PR_SNAPSHOT}" 2>/dev/null || true)"
	[ -n "${failed_candidates}" ] && base_sync_queue+="${failed_candidates}"$'\n'
	FINAL_CI_SWEEP_LISTING_FILE="$(mktemp "${TMPDIR:-/tmp}/final_ci_sweep_listing.XXXXXX" 2>/dev/null || echo "")"
	if [ -z "${FINAL_CI_SWEEP_LISTING_FILE}" ] || ! printf '%s' "${listing}" > "${FINAL_CI_SWEEP_LISTING_FILE}"; then
		echo "REVIEW_FINAL_CI_SWEEP_BASE_SYNC outcome=skip reason=tmp_failed"
		return 0
	fi
	# Read by the pr_checks_lib.sh helpers the base-sync pass calls.
	# shellcheck disable=SC2034
	PR_CHECKS_REPOSITORY="${REPOSITORY}"
	# Oldest failure first, so a long-red PR is not starved by newer ones; a
	# candidate that stopped before any API call (return 2) is not counted.
	# Priority lane (issue #10048): with the lane on, priority heads come
	# first (each group still oldest failure first), and the summary line
	# counts only this pass's deferrals.
	fci_lane_deferred=0
	fci_lane_sorted="$(printf '%s' "${base_sync_queue}" | grep . | sort -k4,4)"
	if [ "${fci_lane_on}" = "true" ] && [ -n "${fci_lane_sorted}" ]; then
		fci_lane_first=""
		fci_lane_rest=""
		while IFS= read -r fci_lane_qline; do
			[ -n "${fci_lane_qline}" ] || continue
			if [ "${fci_lane_prio[${fci_lane_qline%% *}]:-false}" = "true" ]; then
				fci_lane_first+="${fci_lane_qline}"$'\n'
			else
				fci_lane_rest+="${fci_lane_qline}"$'\n'
			fi
		done <<< "${fci_lane_sorted}"
		fci_lane_sorted="${fci_lane_first}${fci_lane_rest}"
	fi
	while read -r number sha ref failed_at; do
		[ -n "${number:-}" ] || continue
		[ "${base_sync_checked}" -lt "${max}" ] || break
		# Priority lane (issue #10048): a base sync dispatches a final CI run
		# too, so it waits under the same hold.
		if [ "${fci_lane_on}" = "true" ] && [ "${fci_lane_hold}" = "true" ] && ! _pr_priority_lane_decide final_ci "${number}" \
			"${fci_lane_prio[${number}]:-false}" "${fci_lane_hold}" "${fci_lane_updated[${number}]:-}" "" "${fci_lane_since}"; then
			fci_lane_deferred=$((fci_lane_deferred + 1))
			continue
		fi
		review_final_ci_sweep_base_sync "${number}" "${sha}" "${ref}" "${failed_at}"
		[ "$?" -eq 2 ] || base_sync_checked=$((base_sync_checked + 1))
	done < <(printf '%s' "${fci_lane_sorted}" | grep .)
	# Loop vital signs: one PIPELINE_LOOP_VITALS line per tick from the listing
	# and snapshot this tick already holds (scripts/pipeline_loop_vitals.py;
	# three reads of its own, never fails the step, PIPELINE_LOOP_VITALS_ENABLED).
	if [ -f "${helpers_dir}/pipeline_loop_vitals.py" ] && [ ! -L "${helpers_dir}/pipeline_loop_vitals.py" ]; then
		PYTHONDONTWRITEBYTECODE=1 timeout 120 python3 "${helpers_dir}/pipeline_loop_vitals.py" --repo "${REPOSITORY}" \
			--listing-file "${FINAL_CI_SWEEP_LISTING_FILE}" --snapshot-file "${FINAL_CI_SWEEP_PR_SNAPSHOT}" 2>/dev/null || true
	fi
	rm -f "${FINAL_CI_SWEEP_LISTING_FILE}"
	echo "REVIEW_FINAL_CI_SWEEP_BASE_SYNC outcome=done candidates=$(printf '%s' "${base_sync_queue}" | grep -c .) checked=${base_sync_checked} cap=${max} deferred_priority_lane=${fci_lane_deferred} api_calls=$(_fci_gh_call_delta "${fci_gh_calls_base_start}" "$(_fci_gh_call_count)")"
	return 0
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
	review_final_ci_sweep_main
fi
