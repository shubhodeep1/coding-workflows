#!/usr/bin/env bash
# auto_release_stable.sh — release the `stable` branch when it is ahead of the
# `stable` tag.
#
# Runs from .github/workflows/auto-release-stable.yml on a schedule. Patch
# fixes merged straight into the `stable` branch (the `claude/*-stable` PRs)
# used to sit unreleased until an operator dispatched test-and-mark-stable.yml
# by hand; consumers pin the *tag*, so they never saw the fix. This script
# dispatches the same release gate automatically, and only when there is
# something to release.
#
# Decision order (every exit is a logged, stable prefix):
#   AUTO_RELEASE_SKIPPED reason=disabled          kill switch
#   AUTO_RELEASE_SKIPPED reason=stable_hold_active to=<v>
#                                                 rollback-stable.yml rolled the
#                                                 tag back; only a deliberate
#                                                 release clears the hold (#9342)
#   AUTO_RELEASE_SKIPPED reason=stable_hold_unknown
#                                                 the hold could not be read;
#                                                 fail closed (a skipped tick
#                                                 costs at most 6 hours)
#   AUTO_RELEASE_SKIPPED reason=up_to_date        branch tip == tag commit
#   AUTO_RELEASE_SKIPPED reason=branch_not_ahead   branch is behind or diverged
#                                                 from the tag; fail closed
#   AUTO_RELEASE_SKIPPED reason=guard_unavailable  the tag lookup, or the
#                                                 tip-scoped gate-run read
#                                                 (lookup=gate_runs_on_tip,
#                                                 issue #10358), failed; fail
#                                                 closed
#   AUTO_RELEASE_SKIPPED reason=release_in_flight the gate (any branch), a
#                                                 promote-main-to-stable run
#                                                 or a legacy mark-stable run
#                                                 is queued/running
#   AUTO_RELEASE_SKIPPED reason=promote_cycle_in_flight tracking_issues=<n,...>
#                                                 an open issue carries
#                                                 PROMOTE_CYCLE_TRACKING_LABEL
#                                                 (a promote cycle is proving
#                                                 main); a patch release now
#                                                 would move stable under it
#                                                 (issue #11980; at most 10
#                                                 numbers listed, ascending; a
#                                                 failed read skips with
#                                                 guard_unavailable
#                                                 lookup=promote_cycle_issues)
#   AUTO_RELEASE_SKIPPED reason=last_gate_failed  the gate already failed or
#                                                 timed out on this exact tip
#                                                 AUTO_RELEASE_STABLE_MAX_ATTEMPTS
#                                                 times; a human must look (a
#                                                 cancelled gate is retried and
#                                                 never counts as an attempt)
#   AUTO_RELEASE_SKIPPED reason=runner_queue_deep the last stable gate failed
#                                                 recently and the Actions
#                                                 queue is deep; a new cycle
#                                                 would wait on the same queue
#   AUTO_RELEASE_SKIPPED reason=runner_wait_long  the oldest queued job of a live
#                                                 queued run of this repository
#                                                 has waited
#                                                 RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES
#                                                 or longer; a new cycle would
#                                                 time out on the same wait
#                                                 (issue #10037; no attempt used)
#   AUTO_RELEASE_SKIPPED reason=ready_pr_pending  an open, non-draft pull request
#                                                 into the release branch has a
#                                                 green ai-review/head-gate on its
#                                                 head, carries ai:ready-to-merge
#                                                 or has an armed auto-merge,
#                                                 ready for less than
#                                                 AUTO_RELEASE_STABLE_READY_PR_MAX_HOURS;
#                                                 its merge would make the gate
#                                                 end RELEASE_STALE_TIP (issue
#                                                 #10344; no attempt used)
#   AUTO_RELEASE_DISPATCHED sha=<tip>
#
# Pending-fixes line (issue #11681), printed once on every tick that passes
# the kill switch, before the stable-hold read and so before any skip or
# dispatch line:
#   AUTO_RELEASE_PENDING_FIXES count=<n> refs=<n,n,...>|none [truncated=true]
#   AUTO_RELEASE_PENDING_FIXES count=unknown refs=none
# count is the number of top-level changelog.d/*.md files in the checkout
# whose first line is exactly `<!-- changelog: fixed -->` (the marker
# scripts/assemble_changelog.py reads; a release removes the fragments it
# assembles, so a fragment still present is not released yet). refs are the
# unique leading numeric filename prefixes (`^[0-9]+-`) of those files, sorted
# ascending and capped at 20 (truncated=true past the cap); past the cap the
# list keeps the 20 lowest numbers, so newer fixes may be missing from refs
# and changelog.d/ must be checked for them. A fragment with a non-numeric
# name counts but adds no ref. The match is byte-exact on the first line: a
# marker whose category word differs in case, or that differs in spacing or
# follows leading blank lines (which the assembler still releases as Fixed),
# is not counted; a marker after body text, or whose `changelog:` word differs
# in case, is not a marker to the assembler either (it releases such a
# fragment under its default category). A missing or unreadable directory
# prints count=unknown refs=none. Right after a release the default branch may
# still hold released fragments until the forward-merge lands. The line makes
# no API call and changes neither the decision, the exit code nor
# GITHUB_OUTPUT; only digits, commas and fixed tokens reach it.
#
# Forward-merge retry (issue #10363), logged before the decision above on
# every tick that passes the kill switch and the stable hold, and never
# changing it, the exit code or GITHUB_OUTPUT:
#   AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=disabled
#   AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=not_needed stable=<tip> base=main compare=behind|identical
#   AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=skipped reason=read_failed lookup=compare|runs|pulls stable=<tip>
#   AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=skipped reason=run_in_flight active_runs=<n> stable=<tip>
#   AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=skipped reason=pr_open pr=<n> stable=<tip>
#   AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=dispatched stable=<tip> base=main compare=ahead|diverged
#   AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=dispatch_failed stable=<tip> base=main (::warning::)
# When the stable tip is not in main (a forward-merge run was cancelled or
# failed; the push trigger does not retry), no forward-merge run is active
# (wedged queued runs aside) and no open same-repository
# auto/forward-merge-stable-* PR carries the tip, the tick dispatches
# forward-merge-stable-to-main.yml once on refs/heads/main. A failed compare,
# runs or pulls read skips the dispatch (fail closed); the next tick tries
# again. A failed per-PR compare only means that PR does not count as
# carrying the tip, so the tick may dispatch; the workflow's own fallback
# dedupe then reuses such a PR instead of opening another.
#
# Ready-PR check (issue #10344): the last check before the dispatch, so it
# costs one GraphQL read per 50 open pull requests (at most 4) only on the
# path that would otherwise dispatch. A pull request counts as ready when it
# is not a draft and its head commit (oid == headRefOid) has
# ai-review/head-gate SUCCESS (that status's createdAt), it or a linked issue
# (closingIssuesReferences only: an issue the pipeline found through its
# title/body fallback is not linked there, so head-gate covers it) carries
# ai:ready-to-merge (the newest labelled event for that label), or it has an
# armed auto-merge (autoMergeRequest.enabledAt; GitHub merges it without
# passing the merge hold). The newest signal is named and dates the PR. The
# head-gate time alone is the older of the status's createdAt and the head
# commit's committedDate, so a review round that re-posts the head-gate
# status cannot reset the age; label and auto-merge times are used as they
# are, so a PR armed or labelled minutes ago on an old head still holds.
# A ready PR older than the bound, or with no readable time, does not hold
# the tick (AUTO_RELEASE_READY_PR_CHECK outcome=bound_reached), so a stuck PR
# delays a release by at most one bound. Fail open: a failed or malformed
# read dispatches as before (AUTO_RELEASE_READY_PR_CHECK outcome=read_failed);
# a listing longer than 4 pages warns and the pages read decide (truncated=true).
#
# Stale-tip retry (issue #10344): the release job of test-and-mark-stable.yml
# dispatches this workflow with stale_tip_run_id=<its run id> after it
# refused to publish with RELEASE_STALE_TIP. That run is still in progress
# (its notify job runs after release), so it would hold this tick with
# release_in_flight. The tick leaves exactly that run out of the in-flight
# count, and only when it is listed active on the release branch and one
# jobs read shows its `release` job completed with conclusion failure, or
# still running with a failed "Assemble changelog fragments" or "Tag version
# and update stable pointer" step (the two RELEASE_STALE_TIP exits)
# (AUTO_RELEASE_STALE_TIP_RETRY outcome=excluded). Anything else counts the
# run as before (outcome=not_excluded reason=<r>; fail closed). Every other
# guard still applies.
#
# Runner-wait check (issue #10037): after every check above and before the
# dispatch, the script measures the current runner wait as the age of the
# oldest `queued` job in the oldest 3 live `queued` runs of this repository
# (issue #10181: a run held by a concurrency group has no jobs and does not
# count; runs older than ZOMBIE_RUN_MAX_QUEUED_HOURS are wedged and left
# out) and skips the tick
# with runner_wait_long while it is RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES or
# longer (0 turns the check off). Bound (AD-2): once the newest gate run on
# the stable branch (any status) is at least
# AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS old, or there is none in the
# listing, the tick dispatches whatever the wait
# (AUTO_RELEASE_RUNNER_WAIT_CHECK outcome=bound_reached), so a long queue
# holds a release for at most one window. Costs 0 reads when disabled or the
# bound is reached, otherwise 1 (2 when more than 100 runs are queued in the
# window) plus at most 3 jobs reads. Fail open: a failed read dispatches as before
# (AUTO_RELEASE_RUNNER_WAIT_CHECK outcome=read_failed).
#
# Runner-queue back-off: every gate cycle files five to nine fixture issues and
# PRs and starts their clarify / plan / implement / review runs. Between
# 2026-11-10 and 2026-11-17 the gate ran 16 times and passed twice; the failed
# cycles (43445515854, 43590943288, 43708007145, 43878140217, 43934729786) all
# timed out waiting for child runs that sat in the queue, and each retry added
# its own fixtures to that queue. The gate's own jobs can start promptly while
# its child runs wait, so the signal is the queue itself: before a dispatch,
# when the newest completed stable gate run (cancelled runs aside) failed or
# timed out less than AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS ago, the script
# reads the number of live queued runs in this repository and skips while it
# is at or above AUTO_RELEASE_STABLE_MAX_QUEUED_RUNS. Live means queued runs
# minus those created more than ZOMBIE_RUN_MAX_QUEUED_HOURS ago: GitHub leaves
# such zero-job runs queued for good and they are not load (issue #10032: 240
# wedged runs alone kept the check from ever passing). With the filter off
# (ZOMBIE_RUN_MAX_QUEUED_HOURS 0 or invalid) the raw count is compared. The
# skipped tick spends no attempt. Once the failure is older than the window, one cycle is dispatched
# whatever the queue, so a deep queue delays a release (a hotfix on a new tip
# included) by at most the window (rounded up to the next 6-hour tick) and
# never holds it for good; if that cycle
# fails too, the window starts again. Only `queued` runs of this repository are
# counted: `pending` runs wait for a concurrency group, not a runner, and other
# repositories' queues are not readable from here.
# Fail-open: an unreadable queue count dispatches as before
# (AUTO_RELEASE_QUEUE_CHECK outcome=read_failed lookup=queued_runs, or
# lookup=wedged_runs when the wedged count cannot be read).
#
# Fixture cleanup before a retry: when a completed gate run in the listing
# (any branch, so the promote cycle's gate_only runs count too) did not
# succeed, open issues and PRs it left behind (title starting `[E2E ` and
# naming that run as `(run <id>)` or `E2E Orchestrate Smoke <id>`, written by
# this token's login) are closed before the back-off and the dispatch, so a
# retry never stacks its fixtures on the previous cycle's and a tick that
# waits for the queue still takes them out of it. A fixture issue's pipeline
# PR (`AI implementation for issue #<N>`, label e2e-smoke-test) is closed by
# the review sweep's smoke-PR backstop on its next tick once the issue is
# closed. Orchestrator projects (ai:orchestrator-tracking /
# ai:orchestrator-managed) are left to
# scripts/orchestrate_poll_smoke_fixture_reap.sh, which closes a project with
# its children. Nothing is deleted and no comment is posted (eleven workflows
# start on issue_comment); the log line is the record. Each search reads one
# page of 100. Fail-open: any failed read or close is logged
# (AUTO_RELEASE_FIXTURE_CLEANUP) and the dispatch decision goes ahead.
#
# Retry budget: a gate that failed on the current tip is re-dispatched on the
# next tick until AUTO_RELEASE_STABLE_MAX_ATTEMPTS completed runs on that tip
# have ended in failure / timed_out / startup_failure. A transient failure (a
# GitHub-side push rejection, a runner loss after the tests ran) therefore
# releases on a later tick by itself; a deterministic failure stops costing
# gate runs after the budget and waits for the branch to move (a workflow-heal
# hotfix on `stable` is such a move) or for a human re-run. Attempts are
# counted from a tip-scoped read of the gate's runs (branch=<stable>,
# head_sha=<tip>, newest 100 runs), so newer gate_only runs on other branches
# cannot push the tip's failures out of view; a failed read skips the tick
# with AUTO_RELEASE_SKIPPED reason=guard_unavailable lookup=gate_runs_on_tip
# (issue #10358).
#
# API calls per run (§15): 1 contents read (the stable hold,
# scripts/stable_hold.sh read), 2 ref reads (+1 to dereference an annotated tag),
# 1 compare, 4 workflow-runs lists (the release gate, promote-main-to-stable,
# the legacy mark-stable path, plus the tip-scoped gate list of issue #10358),
# 1 issues read (the promote-cycle hold of issue #11980, only when stable is
# ahead of its tag and no release run is in flight),
# at most 1 dispatch, plus at most 1
# release-blocker report (`POST repos/<self>/dispatches`) per tick. The
# reporters read no data of their own: they reuse the run lists (the
# tip-scoped gate list for the per-tip checks), the tag object
# (`.tagger.date`) and the compare response (commit and base-commit dates).
# Only when the newest completed stable gate run failed inside the back-off
# window: +1 queued-runs count, and +1 wedged-runs count only when that count
# is at or above the limit and the wedged filter is on. Only when a completed gate run in the listing did not succeed: +1 user
# read and +2 searches (open `[E2E` issues, open `[E2E` PRs; the search API
# needs the type), then 1 PATCH per closed fixture (at most
# AUTO_RELEASE_STABLE_FIXTURE_CLEANUP_MAX). The gate-run listing already
# fetched answers "is that run completed", so no run is read again.
# Only on the path that would dispatch, with the ready-PR check on: +1
# GraphQL read per 50 open pull requests into the release branch (at most 4).
# Only when AUTO_RELEASE_STALE_TIP_RUN_ID names a run listed active on the
# release branch: +1 jobs read for that run.
# Forward-merge retry (issue #10363): +1 compare (main...<tip>) per tick that
# passes the stable hold; only when stable is not in main: +1 forward-merge
# runs list, then (no run active) +1 paginated open-PR list into main plus at
# most 5 compares (<tip>...<PR head>), and at most 1 dispatch.
#
# Release-blocker reporters (stuck-states P4 / release-blocker Phase 2a,
# Refs #8291). Before the matching AUTO_RELEASE_* line, and without changing
# it, the exit code or GITHUB_OUTPUT, the tick sends one `release_blocker`
# heal report (workflow_failure_heal.py build-blocker-payload +
# request-report-identity + wrap-dispatch) when:
#   last_gate_failed      the gate budget is spent on the tip and the newest
#                         failed gate run ended RELEASE_BLOCKER_GATE_FAILED_MIN_AGE_SECS
#                         ago or longer (that run goes in run_refs when it
#                         ended failure or timed_out; a startup_failure run
#                         is named in the evidence only)
#   release_in_flight     the oldest active gate / promote / mark-stable run
#                         started RELEASE_BLOCKER_IN_FLIGHT_MIN_AGE_SECS ago or
#                         longer (the run is named in the evidence only: the
#                         intake drops claimed runs that did not fail)
#   stable_release_stale  neither of the above reported, no gate run on the
#                         tip exists other than completed cancelled runs, and
#                         the unreleased
#                         work (max of the tag time and the oldest unreleased
#                         commit) has waited RELEASE_BLOCKER_STABLE_STALE_SECS
#                         or longer; on the dispatch path the gate is still
#                         dispatched afterwards
# Log lines:
#   RELEASE_BLOCKER_REPORTED reason=<r> age=<n> branch=<b> sha=<tip> run_ref=<id|none>
#   RELEASE_BLOCKER_REPORT_SKIPPED reason=disabled|payload_invalid|dispatch_denied|guard_unavailable blocker=<r> ...
# payload_invalid and dispatch_denied also send a Telegram WARNING. A
# reporter failure never fails or delays the tick.
#
# Environment (all optional unless stated):
#   GITHUB_REPOSITORY (required)        owner/repo
#   GH_TOKEN (required)                 token able to dispatch workflows
#   AUTO_RELEASE_STABLE_ENABLED         default true
#   AUTO_RELEASE_STABLE_BRANCH          default stable
#   AUTO_RELEASE_STABLE_TAG             default stable
#   AUTO_RELEASE_STABLE_WORKFLOW_FILE   default test-and-mark-stable.yml
#   AUTO_RELEASE_STABLE_MAX_ATTEMPTS    default 3 (failed gate runs per tip
#                                       before the tip is held)
#   STABLE_HOLD_BRANCH / STABLE_HOLD_FILE  read by scripts/stable_hold.sh
#                                       (defaults ai/stable-hold, stable-hold.json)
#   RELEASE_BLOCKER_HEAL_ENABLED        default true (kill switch for the
#                                       release-blocker reporters)
#   RELEASE_BLOCKER_GATE_FAILED_MIN_AGE_SECS  default 86400
#   RELEASE_BLOCKER_IN_FLIGHT_MIN_AGE_SECS    default 21600
#   RELEASE_BLOCKER_STABLE_STALE_SECS         default 86400
#                                       (a non-integer threshold warns and
#                                       falls back to its default)
#   RELEASE_BLOCKER_HEAL_PY             default scripts/workflow_failure_heal.py
#   TG_BOT_SECRET / TG_ADMIN_CHAT_ID    Telegram WARNING when a report is not
#                                       delivered (no-op when unset)
#   AUTO_RELEASE_STABLE_MAX_QUEUED_RUNS default 100 (live queued runs in the
#                                       repository, wedged runs left out,
#                                       at or above which a retry
#                                       after a recent failed gate waits;
#                                       0 disables the back-off)
#   AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS
#                                       default 24 (how long after a failed
#                                       gate the back-off applies; after it
#                                       one cycle runs whatever the queue)
#   AUTO_RELEASE_STABLE_FIXTURE_CLEANUP_ENABLED
#                                       default true
#   AUTO_RELEASE_STABLE_FIXTURE_CLEANUP_MAX
#                                       default 30 (fixtures closed per tick)
#   RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES
#                                       default 30 (oldest queued job wait
#                                       at or above which the tick skips with
#                                       runner_wait_long; 0 disables the check)
#   AUTO_RELEASE_STABLE_READY_PR_MAX_HOURS
#                                       default 6 (how long a ready pull
#                                       request into the release branch holds
#                                       the dispatch; 0 disables the check)
#   AUTO_RELEASE_STALE_TIP_RUN_ID       default empty (set by the gate's
#                                       release job after RELEASE_STALE_TIP
#                                       through the stale_tip_run_id input)
#   AUTO_RELEASE_FORWARD_MERGE_RETRY_ENABLED
#                                       default true (kill switch for the
#                                       forward-merge retry, issue #10363)
#   PROMOTE_CYCLE_TRACKING_LABEL        default ai:comprehensive-test-pending
#                                       (issue #11980: an open issue with it
#                                       holds the release)
#   GITHUB_OUTPUT                       receives dispatched=/sha=

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/gh_helpers.sh" 2>/dev/null || true
type gh_retry >/dev/null 2>&1 || gh_retry() { "$@"; }
# Issue #9473: wedged-queued run filter from gh_helpers.sh. When the helpers
# could not be sourced, these no-op fallbacks keep the pre-#9473 behaviour
# (every queued run counts as active).
declare -F zombie_queued_cutoff_epoch >/dev/null 2>&1 || zombie_queued_cutoff_epoch()
{
	printf '0'
}
declare -F zombie_queued_jq_def >/dev/null 2>&1 || zombie_queued_jq_def()
{
	printf '%s\n' 'def is_wedged_queued($cutoff): false;'
}
declare -F zombie_queued_log_ignored >/dev/null 2>&1 || zombie_queued_log_ignored()
{
	cat >/dev/null 2>&1 || true
	return 0
}
# Issue #10037: runner-wait reader from gh_helpers.sh. Without the helpers the
# check fails open (dispatch as before).
declare -F release_gate_oldest_queued_wait >/dev/null 2>&1 || release_gate_oldest_queued_wait()
{
	echo "outcome=read_failed oldest_queued_min=- queued_in_window=- calls=0"
}
# Issue #10032: without gh_helpers.sh, the queue count is the raw total read
# once (the pre-#10032 behaviour), reported as "<total>\t0".
declare -F zombie_queued_live_count >/dev/null 2>&1 || zombie_queued_live_count()
{
	local zq_fallback_json zq_fallback_total
	zq_fallback_json="$(gh_retry gh api "repos/${1}/actions/runs?status=queued&per_page=1" 2>/dev/null || true)"
	zq_fallback_total="$(printf '%s' "${zq_fallback_json}" | jq -r 'if (.total_count | type) == "number" then .total_count else empty end' 2>/dev/null || true)"
	[[ "${zq_fallback_total}" =~ ^[0-9]{1,12}$ ]] || return 1
	printf '%s\t0\n' "${zq_fallback_total}"
}
source "${SCRIPT_DIR}/tg_helpers.sh" 2>/dev/null || true
type tg_send_msg >/dev/null 2>&1 || tg_send_msg() { return 0; }

AUTO_RELEASE_STABLE_ENABLED="${AUTO_RELEASE_STABLE_ENABLED:-true}"
AUTO_RELEASE_STABLE_BRANCH="${AUTO_RELEASE_STABLE_BRANCH:-stable}"
AUTO_RELEASE_STABLE_TAG="${AUTO_RELEASE_STABLE_TAG:-stable}"
AUTO_RELEASE_STABLE_WORKFLOW_FILE="${AUTO_RELEASE_STABLE_WORKFLOW_FILE:-test-and-mark-stable.yml}"
AUTO_RELEASE_STABLE_MAX_ATTEMPTS="${AUTO_RELEASE_STABLE_MAX_ATTEMPTS:-3}"
RELEASE_BLOCKER_HEAL_ENABLED="${RELEASE_BLOCKER_HEAL_ENABLED:-true}"
RELEASE_BLOCKER_GATE_FAILED_MIN_AGE_SECS="${RELEASE_BLOCKER_GATE_FAILED_MIN_AGE_SECS:-86400}"
RELEASE_BLOCKER_IN_FLIGHT_MIN_AGE_SECS="${RELEASE_BLOCKER_IN_FLIGHT_MIN_AGE_SECS:-21600}"
RELEASE_BLOCKER_STABLE_STALE_SECS="${RELEASE_BLOCKER_STABLE_STALE_SECS:-86400}"
RELEASE_BLOCKER_HEAL_PY="${RELEASE_BLOCKER_HEAL_PY:-${SCRIPT_DIR}/workflow_failure_heal.py}"
AUTO_RELEASE_STABLE_MAX_QUEUED_RUNS="${AUTO_RELEASE_STABLE_MAX_QUEUED_RUNS:-100}"
AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS="${AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS:-24}"
AUTO_RELEASE_STABLE_FIXTURE_CLEANUP_ENABLED="${AUTO_RELEASE_STABLE_FIXTURE_CLEANUP_ENABLED:-true}"
AUTO_RELEASE_STABLE_FIXTURE_CLEANUP_MAX="${AUTO_RELEASE_STABLE_FIXTURE_CLEANUP_MAX:-30}"
RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES="${RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES:-30}"
AUTO_RELEASE_STABLE_READY_PR_MAX_HOURS="${AUTO_RELEASE_STABLE_READY_PR_MAX_HOURS:-6}"
AUTO_RELEASE_STALE_TIP_RUN_ID="${AUTO_RELEASE_STALE_TIP_RUN_ID:-}"
AUTO_RELEASE_FORWARD_MERGE_RETRY_ENABLED="${AUTO_RELEASE_FORWARD_MERGE_RETRY_ENABLED:-true}"
PROMOTE_CYCLE_TRACKING_LABEL="${PROMOTE_CYCLE_TRACKING_LABEL:-ai:comprehensive-test-pending}"

for required_env in GITHUB_REPOSITORY GH_TOKEN; do
	if [ -z "${!required_env:-}" ]; then
		echo "::error::auto_release_stable.sh requires ${required_env}."
		exit 1
	fi
done
if ! [[ "${AUTO_RELEASE_STABLE_MAX_ATTEMPTS}" =~ ^[0-9]+$ ]] || [ "${AUTO_RELEASE_STABLE_MAX_ATTEMPTS}" -lt 1 ]; then
	echo "::error::AUTO_RELEASE_STABLE_MAX_ATTEMPTS must be a positive integer (got '${AUTO_RELEASE_STABLE_MAX_ATTEMPTS}')."
	exit 1
fi
# The reporter must never stop a release, so a bad threshold (for example a
# typo in a repository variable) warns and falls back instead of exiting.
for release_blocker_threshold_spec in RELEASE_BLOCKER_GATE_FAILED_MIN_AGE_SECS:86400 RELEASE_BLOCKER_IN_FLIGHT_MIN_AGE_SECS:21600 RELEASE_BLOCKER_STABLE_STALE_SECS:86400; do
	release_blocker_threshold_name="${release_blocker_threshold_spec%%:*}"
	release_blocker_threshold_default="${release_blocker_threshold_spec#*:}"
	if ! [[ "${!release_blocker_threshold_name}" =~ ^[0-9]{1,10}$ ]]; then
		release_blocker_threshold_shown="$(printf '%s' "${!release_blocker_threshold_name}" | tr -cd 'A-Za-z0-9_.:+-')"
		echo "::warning::${release_blocker_threshold_name} must be a non-negative integer (got '${release_blocker_threshold_shown:0:40}'); using ${release_blocker_threshold_default}."
		printf -v "${release_blocker_threshold_name}" '%s' "${release_blocker_threshold_default}"
	fi
done

# A malformed knob falls back to its default with a warning: the back-off and
# the cleanup are additions to the dispatch decision and must not stop it.
# The digit caps keep the 10# arithmetic below far from overflow.
if ! [[ "${AUTO_RELEASE_STABLE_MAX_QUEUED_RUNS}" =~ ^[0-9]{1,6}$ ]]; then
	echo "::warning::AUTO_RELEASE_STABLE_MAX_QUEUED_RUNS is not a non-negative integer of at most 6 digits; using 100."
	AUTO_RELEASE_STABLE_MAX_QUEUED_RUNS=100
fi
AUTO_RELEASE_STABLE_MAX_QUEUED_RUNS=$((10#${AUTO_RELEASE_STABLE_MAX_QUEUED_RUNS}))
if ! [[ "${AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS}" =~ ^[0-9]{1,5}$ ]]; then
	echo "::warning::AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS is not a non-negative integer of at most 5 digits; using 24."
	AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS=24
fi
AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS=$((10#${AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS}))
if ! [[ "${AUTO_RELEASE_STABLE_FIXTURE_CLEANUP_MAX}" =~ ^[0-9]{1,3}$ ]]; then
	echo "::warning::AUTO_RELEASE_STABLE_FIXTURE_CLEANUP_MAX is not a non-negative integer of at most 3 digits; using 30."
	AUTO_RELEASE_STABLE_FIXTURE_CLEANUP_MAX=30
fi
AUTO_RELEASE_STABLE_FIXTURE_CLEANUP_MAX=$((10#${AUTO_RELEASE_STABLE_FIXTURE_CLEANUP_MAX}))
if ! [[ "${RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES}" =~ ^[0-9]{1,5}$ ]]; then
	echo "::warning::RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES is not a non-negative integer of at most 5 digits; using 30."
	RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES=30
fi
RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES=$((10#${RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES}))
if ! [[ "${AUTO_RELEASE_STABLE_READY_PR_MAX_HOURS}" =~ ^[0-9]{1,5}$ ]]; then
	echo "::warning::AUTO_RELEASE_STABLE_READY_PR_MAX_HOURS is not a non-negative integer of at most 5 digits; using 6."
	AUTO_RELEASE_STABLE_READY_PR_MAX_HOURS=6
fi
AUTO_RELEASE_STABLE_READY_PR_MAX_HOURS=$((10#${AUTO_RELEASE_STABLE_READY_PR_MAX_HOURS}))

emit_output()
{
	if [ -n "${GITHUB_OUTPUT:-}" ]; then
		printf '%s=%s\n' "$1" "$2" >> "${GITHUB_OUTPUT}"
	fi
}

skip_release()
{
	local reason="$1"
	local detail="${2:-}"
	echo "AUTO_RELEASE_SKIPPED reason=${reason}${detail:+ ${detail}}"
	emit_output dispatched false
	emit_output sha ""
	exit 0
}

is_truthy()
{
	case "$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]')" in
		1|true|yes|on) return 0 ;;
		*) return 1 ;;
	esac
}

# --- Release-blocker reporters (Refs #8291) ----------------------------------
# Every function below is called as `<fn> || true`, so errexit is off inside
# them: each step is checked explicitly and none can fail the tick.
release_blocker_fired="false"
RELEASE_BLOCKER_WORK_DIR=""
# Removes the evidence, payload, OIDC token and envelope files on every path.
trap 'if [ -n "${RELEASE_BLOCKER_WORK_DIR}" ]; then rm -rf "${RELEASE_BLOCKER_WORK_DIR}"; fi' EXIT

# Print an API-derived value reduced to safe characters, at most 200 bytes.
release_blocker_safe()
{
	local release_blocker_safe_value
	release_blocker_safe_value="$(printf '%s' "${1:-}" | tr -cd 'A-Za-z0-9_.:/@+=-')"
	printf '%s' "${release_blocker_safe_value:0:200}"
}

# Print floor(now - <iso>) clamped at 0; nothing for a missing or unparseable
# timestamp (callers treat empty as "age unknown").
release_blocker_age_from_iso()
{
	local release_blocker_iso="${1:-}"
	[ -n "${release_blocker_iso}" ] || return 0
	jq -rn --arg ts "${release_blocker_iso}" '($ts | sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601?) as $t | [((now - $t) | floor), 0] | max' 2>/dev/null || true
}

# Print the Actions URL of a run in this repository, or `none` when the id is
# not numeric (URLs are rebuilt from ids, never copied from html_url).
release_blocker_run_url()
{
	local release_blocker_url_id="${1:-}"
	if [[ "${release_blocker_url_id}" =~ ^[0-9]{1,20}$ ]]; then
		printf '%s/%s/actions/runs/%s' "$(release_blocker_safe "${GITHUB_SERVER_URL:-https://github.com}")" "${GITHUB_REPOSITORY}" "${release_blocker_url_id}"
	else
		printf 'none'
	fi
}

release_blocker_ensure_work_dir()
{
	if [ -z "${RELEASE_BLOCKER_WORK_DIR}" ]; then
		RELEASE_BLOCKER_WORK_DIR="$(mktemp -d 2>/dev/null)" || RELEASE_BLOCKER_WORK_DIR=""
	fi
	[ -n "${RELEASE_BLOCKER_WORK_DIR}" ] && [ -d "${RELEASE_BLOCKER_WORK_DIR}" ]
}

# Print the common evidence header: the fixed first line keeps the fingerprint
# stable across ticks.
release_blocker_evidence_header()
{
	local release_blocker_header_reason="$1" release_blocker_header_age="$2" release_blocker_header_threshold="$3"
	printf 'reason=%s\n' "${release_blocker_header_reason}"
	printf 'branch=%s tip=%s tag=%s tag_commit=%s\n' "$(release_blocker_safe "${AUTO_RELEASE_STABLE_BRANCH}")" "${branch_tip}" "$(release_blocker_safe "${AUTO_RELEASE_STABLE_TAG}")" "${tag_commit:-none}"
	printf 'age_secs=%s threshold_secs=%s\n' "${release_blocker_header_age}" "${release_blocker_header_threshold}"
}

release_blocker_alert()
{
	local release_blocker_alert_skip="$1" release_blocker_alert_reason="$2"
	local release_blocker_alert_pid release_blocker_alert_waited=0
	# tg_send_msg's curl has no time limit, so the send runs in the background
	# and is abandoned after 30 seconds (150 polls of 0.2 s), as in
	# promote_main_cycle.sh, so a stalled Telegram never delays the tick.
	( tg_send_msg "Release blocker report could not be dispatched (${release_blocker_alert_skip}): ${release_blocker_alert_reason} on $(release_blocker_safe "${AUTO_RELEASE_STABLE_BRANCH}"). Refs #8291" WARNING >/dev/null 2>&1 || true ) &
	release_blocker_alert_pid=$!
	while kill -0 "${release_blocker_alert_pid}" 2>/dev/null && [ "${release_blocker_alert_waited}" -lt 150 ]; do
		sleep 0.2
		release_blocker_alert_waited=$((release_blocker_alert_waited + 1))
	done
	if kill -0 "${release_blocker_alert_pid}" 2>/dev/null; then
		pkill -P "${release_blocker_alert_pid}" 2>/dev/null || true
		kill "${release_blocker_alert_pid}" 2>/dev/null || true
		echo "::warning::Release blocker Telegram alert timed out after 30s; not sent."
	fi
	wait "${release_blocker_alert_pid}" 2>/dev/null || true
}

# report_release_blocker <reason> <age_secs> <evidence_file> [failed_run_id]
# Build, sign, envelope and send one release_blocker heal report. Returns 0.
report_release_blocker()
{
	local rb_reason="$1" rb_age="$2" rb_evidence="$3" rb_run_id="${4:-}"
	local rb_branch="" rb_payload="" rb_identity="" rb_envelope="" rb_error="" rb_identity_status="" rb_detail=""
	rb_branch="$(release_blocker_safe "${AUTO_RELEASE_STABLE_BRANCH}")"
	release_blocker_fired="true"
	if ! is_truthy "${RELEASE_BLOCKER_HEAL_ENABLED}"; then
		echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=disabled blocker=${rb_reason}"
		return 0
	fi
	if ! release_blocker_ensure_work_dir; then
		echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=payload_invalid blocker=${rb_reason} stage=build detail=work_dir_unavailable"
		release_blocker_alert payload_invalid "${rb_reason}"
		return 0
	fi
	rb_payload="${RELEASE_BLOCKER_WORK_DIR}/payload.json"
	rb_identity="${RELEASE_BLOCKER_WORK_DIR}/report_identity.jwt"
	rb_envelope="${RELEASE_BLOCKER_WORK_DIR}/dispatch.json"
	rb_error="${RELEASE_BLOCKER_WORK_DIR}/error.txt"
	local -a rb_build_args=(
		build-blocker-payload
		--repo "${GITHUB_REPOSITORY}"
		--workflow-name "${GITHUB_WORKFLOW:-Auto release stable}"
		--reason "${rb_reason}"
		--evidence-file "${rb_evidence}"
		--age-secs "${rb_age}"
		--head-branch "${AUTO_RELEASE_STABLE_BRANCH}"
		--head-sha "${branch_tip}"
	)
	if [ "${rb_reason}" = "last_gate_failed" ] && [[ "${rb_run_id}" =~ ^[0-9]{1,20}$ ]]; then
		rb_build_args+=(--run-id "${rb_run_id}")
	fi
	if [[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]{1,20}$ ]]; then
		rb_build_args+=(
			--reporter-run-id "${GITHUB_RUN_ID}"
			--reporter-run-url "$(release_blocker_run_url "${GITHUB_RUN_ID}")"
		)
		if [[ "${GITHUB_RUN_ATTEMPT:-1}" =~ ^[0-9]{1,10}$ ]]; then
			rb_build_args+=(--reporter-run-attempt "${GITHUB_RUN_ATTEMPT:-1}")
		fi
	fi
	if ! python3 "${RELEASE_BLOCKER_HEAL_PY}" "${rb_build_args[@]}" > "${rb_payload}" 2> "${rb_error}"; then
		rb_detail="$(release_blocker_safe "$(head -c 200 "${rb_error}" 2>/dev/null | tr '\n' ' ' | tr ' ' '_')")"
		echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=payload_invalid blocker=${rb_reason} stage=build detail=${rb_detail:-none}"
		release_blocker_alert payload_invalid "${rb_reason}"
		return 0
	fi
	local -a rb_wrap_args=(wrap-dispatch --payload-json "${rb_payload}")
	if [ -n "${ACTIONS_ID_TOKEN_REQUEST_URL:-}" ]; then
		rb_identity_status="$(python3 "${RELEASE_BLOCKER_HEAL_PY}" request-report-identity --out "${rb_identity}" 2>/dev/null || echo "identity=absent reason=helper_failed")"
		rb_identity_status="$(printf '%s' "${rb_identity_status}" | head -1 | tr -cd 'A-Za-z0-9_=. -')"
		echo "Release blocker report identity: ${rb_identity_status:-identity=absent reason=unknown} blocker=${rb_reason}"
		if [ -s "${rb_identity}" ]; then
			rb_wrap_args+=(--report-identity-file "${rb_identity}")
		fi
	else
		echo "Release blocker report identity: identity=absent reason=oidc_unavailable blocker=${rb_reason}"
	fi
	if ! python3 "${RELEASE_BLOCKER_HEAL_PY}" "${rb_wrap_args[@]}" > "${rb_envelope}" 2> "${rb_error}"; then
		rm -f "${rb_identity}"
		echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=payload_invalid blocker=${rb_reason} stage=wrap"
		release_blocker_alert payload_invalid "${rb_reason}"
		return 0
	fi
	rm -f "${rb_identity}"
	if ! gh_retry gh api -X POST "repos/${GITHUB_REPOSITORY}/dispatches" --input "${rb_envelope}" >/dev/null 2> "${rb_error}"; then
		rm -f "${rb_envelope}"
		rb_detail="$(release_blocker_safe "$(head -c 200 "${rb_error}" 2>/dev/null | tr '\n' ' ' | tr ' ' '_')")"
		echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=dispatch_denied blocker=${rb_reason} detail=${rb_detail:-none}"
		echo "::warning::Release blocker report ${rb_reason} on ${rb_branch} could not be dispatched to ${GITHUB_REPOSITORY}."
		release_blocker_alert dispatch_denied "${rb_reason}"
		return 0
	fi
	rm -f "${rb_envelope}"
	echo "RELEASE_BLOCKER_REPORTED reason=${rb_reason} age=${rb_age} branch=${rb_branch} sha=${branch_tip} run_ref=${rb_run_id:-none}"
	return 0
}

# release_in_flight: the oldest active run across the three lists the tick
# already read, aged from run_started_at (created_at when absent).
release_blocker_check_in_flight()
{
	local rb_fields="" rb_id="" rb_status="" rb_started="" rb_file="" rb_age="" rb_evidence=""
	rb_fields="$(printf '%s\n%s\n%s\n' "${runs_json}" "${promote_runs_json}" "${legacy_runs_json}" | jq -rs --arg gate_file "${AUTO_RELEASE_STABLE_WORKFLOW_FILE}" '
		[$gate_file, "promote-main-to-stable.yml", "mark-stable.yml"] as $files
		| [to_entries[] | .key as $i | .value.workflow_runs[]?
			| select(.status == "queued" or .status == "in_progress" or .status == "waiting" or .status == "requested" or .status == "pending")
			| {id: ((.id // "") | tostring), status: (.status // ""), started: ((.run_started_at // .created_at // "") | tostring), file: $files[$i]}
			| select(.started != "")]
		| sort_by(.started) | first // empty
		| .id, .status, .started, .file' 2>/dev/null)" || rb_fields=""
	{ IFS= read -r rb_id; IFS= read -r rb_status; IFS= read -r rb_started; IFS= read -r rb_file; } <<< "${rb_fields}" || true
	rb_age="$(release_blocker_age_from_iso "${rb_started:-}")"
	if [ -z "${rb_age}" ]; then
		echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=guard_unavailable blocker=release_in_flight lookup=run_started_at"
		return 0
	fi
	if [ "${rb_age}" -lt "${RELEASE_BLOCKER_IN_FLIGHT_MIN_AGE_SECS}" ]; then
		return 0
	fi
	release_blocker_ensure_work_dir || { echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=payload_invalid blocker=release_in_flight stage=build detail=work_dir_unavailable"; release_blocker_fired="true"; return 0; }
	rb_evidence="${RELEASE_BLOCKER_WORK_DIR}/evidence.txt"
	{
		release_blocker_evidence_header release_in_flight "${rb_age}" "${RELEASE_BLOCKER_IN_FLIGHT_MIN_AGE_SECS}"
		printf 'active_run=%s workflow=%s status=%s started_at=%s active_runs=%s\n' "$(release_blocker_run_url "${rb_id}")" "$(release_blocker_safe "${rb_file}")" "$(release_blocker_safe "${rb_status}")" "$(release_blocker_safe "${rb_started}")" "${active_count}"
	} > "${rb_evidence}" 2>/dev/null || true
	report_release_blocker release_in_flight "${rb_age}" "${rb_evidence}" || true
}

# last_gate_failed: the newest failed gate run on the tip, aged from its
# updated_at (no created_at fallback, which would overstate the age).
release_blocker_check_gate_failed()
{
	local rb_fields="" rb_id="" rb_updated="" rb_conclusion="" rb_claim_id="" rb_age="" rb_evidence=""
	# Issue #10358: the tip-scoped list, so a failed run pushed out of the
	# shared any-branch page is still found.
	rb_fields="$(printf '%s' "${tip_runs_json:-}" | jq -r --arg sha "${branch_tip}" --arg branch "${AUTO_RELEASE_STABLE_BRANCH}" '[.workflow_runs[]? | select(.status == "completed" and .head_sha == $sha and .head_branch == $branch and (.conclusion == "failure" or .conclusion == "timed_out" or .conclusion == "startup_failure"))] | sort_by(.created_at) | last // empty | ((.id // "") | tostring), ((.updated_at // "") | tostring), ((.conclusion // "") | tostring)' 2>/dev/null)" || rb_fields=""
	{ IFS= read -r rb_id; IFS= read -r rb_updated; IFS= read -r rb_conclusion; } <<< "${rb_fields}" || true
	rb_age="$(release_blocker_age_from_iso "${rb_updated:-}")"
	if [ -z "${rb_age}" ]; then
		echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=guard_unavailable blocker=last_gate_failed lookup=updated_at"
		return 0
	fi
	if [ "${rb_age}" -lt "${RELEASE_BLOCKER_GATE_FAILED_MIN_AGE_SECS}" ]; then
		return 0
	fi
	[[ "${rb_id}" =~ ^[0-9]{1,20}$ ]] || rb_id=""
	# Claim the run in run_refs only when it has a failed job: a
	# startup_failure run has no jobs, so the intake's bind_report_claims
	# would drop it as run_not_failed and reject the report (no_bound_runs).
	# It stays named in the evidence; the report then binds its reporter run.
	case "${rb_conclusion}" in
		failure|timed_out) rb_claim_id="${rb_id}" ;;
		*) rb_claim_id="" ;;
	esac
	release_blocker_ensure_work_dir || { echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=payload_invalid blocker=last_gate_failed stage=build detail=work_dir_unavailable"; release_blocker_fired="true"; return 0; }
	rb_evidence="${RELEASE_BLOCKER_WORK_DIR}/evidence.txt"
	{
		release_blocker_evidence_header last_gate_failed "${rb_age}" "${RELEASE_BLOCKER_GATE_FAILED_MIN_AGE_SECS}"
		printf 'gate_run=%s conclusion=%s updated_at=%s attempts=%s max=%s\n' "$(release_blocker_run_url "${rb_id}")" "$(release_blocker_safe "${last_conclusion_on_tip:-}")" "$(release_blocker_safe "${rb_updated}")" "${failed_attempts_on_tip}" "${AUTO_RELEASE_STABLE_MAX_ATTEMPTS}"
	} > "${rb_evidence}" 2>/dev/null || true
	report_release_blocker last_gate_failed "${rb_age}" "${rb_evidence}" "${rb_claim_id}" || true
}

# stable_release_stale: pending_since = max(tag time, oldest unreleased commit
# date), both from responses the tick already fetched. A fresh patch on top
# of an old tag therefore does not read as stale. Only reported while no gate
# run has started on the tip (the plan's condition): once a gate ran there,
# release_in_flight / last_gate_failed own the blocker, and promoted commits
# keep their `main` dates, so a running release would otherwise read as stale.
# A completed `cancelled` run does not count: it spends no attempt and no
# other reporter owns it, so a tip whose gates keep being cancelled still
# reaches this report.
release_blocker_check_stale()
{
	local rb_tag_time="" rb_tag_age="" rb_commit_age="" rb_age="" rb_pending_since="" rb_last_gate="" rb_last_id="" rb_last_conclusion="" rb_evidence="" rb_gate_runs_on_tip=""
	if [ "${release_blocker_fired}" = "true" ]; then
		return 0
	fi
	# Issue #10358: the gate count and the last gate come from the
	# tip-scoped list; without it the tick cannot tell whether a gate ran on
	# the tip, so the report is skipped (fail closed).
	if [ "${tip_runs_ok:-false}" != "true" ]; then
		echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=guard_unavailable blocker=stable_release_stale lookup=gate_runs"
		return 0
	fi
	rb_gate_runs_on_tip="$(printf '%s' "${tip_runs_json}" | jq -r --arg sha "${branch_tip}" --arg branch "${AUTO_RELEASE_STABLE_BRANCH}" '[.workflow_runs[]? | select(.head_sha == $sha and .head_branch == $branch and ((.status == "completed" and .conclusion == "cancelled") | not))] | length' 2>/dev/null)" || rb_gate_runs_on_tip=""
	if ! [[ "${rb_gate_runs_on_tip}" =~ ^[0-9]+$ ]]; then
		echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=guard_unavailable blocker=stable_release_stale lookup=gate_runs"
		return 0
	fi
	if [ "${rb_gate_runs_on_tip}" -ne 0 ]; then
		return 0
	fi
	rb_tag_time="${tag_tagger_date:-}"
	[ -n "${rb_tag_time}" ] || rb_tag_time="${compare_base_commit_date:-}"
	rb_tag_age=""
	if [[ "${tag_commit:-}" =~ ^[0-9a-f]{40}$ ]]; then
		rb_tag_age="$(release_blocker_age_from_iso "${rb_tag_time}")"
	fi
	if [ -z "${rb_tag_age}" ]; then
		echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=guard_unavailable blocker=stable_release_stale lookup=tag_time"
		return 0
	fi
	rb_commit_age="$(release_blocker_age_from_iso "${compare_oldest_commit_date:-}")"
	if [ -z "${rb_commit_age}" ]; then
		echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=guard_unavailable blocker=stable_release_stale lookup=commit_date"
		return 0
	fi
	if [ "${rb_tag_age}" -le "${rb_commit_age}" ]; then
		rb_age="${rb_tag_age}"
		rb_pending_since="${rb_tag_time}"
	else
		rb_age="${rb_commit_age}"
		rb_pending_since="${compare_oldest_commit_date}"
	fi
	if [ "${rb_age}" -lt "${RELEASE_BLOCKER_STABLE_STALE_SECS}" ]; then
		return 0
	fi
	rb_last_gate="$(printf '%s' "${tip_runs_json}" | jq -r --arg sha "${branch_tip}" --arg branch "${AUTO_RELEASE_STABLE_BRANCH}" '[.workflow_runs[]? | select(.status == "completed" and .head_sha == $sha and .head_branch == $branch)] | sort_by(.created_at) | last // empty | ((.id // "") | tostring), ((.conclusion // "") | tostring)' 2>/dev/null)" || rb_last_gate=""
	{ IFS= read -r rb_last_id; IFS= read -r rb_last_conclusion; } <<< "${rb_last_gate}" || true
	release_blocker_ensure_work_dir || { echo "RELEASE_BLOCKER_REPORT_SKIPPED reason=payload_invalid blocker=stable_release_stale stage=build detail=work_dir_unavailable"; release_blocker_fired="true"; return 0; }
	rb_evidence="${RELEASE_BLOCKER_WORK_DIR}/evidence.txt"
	{
		release_blocker_evidence_header stable_release_stale "${rb_age}" "${RELEASE_BLOCKER_STABLE_STALE_SECS}"
		rb_last_conclusion="$(release_blocker_safe "${rb_last_conclusion:-}")"
		printf 'pending_since=%s tag_time=%s oldest_unreleased_commit=%s last_gate_on_tip=%s conclusion=%s\n' "$(release_blocker_safe "${rb_pending_since}")" "$(release_blocker_safe "${rb_tag_time}")" "$(release_blocker_safe "${compare_oldest_commit_date}")" "$(release_blocker_run_url "${rb_last_id:-}")" "${rb_last_conclusion:-none}"
	} > "${rb_evidence}" 2>/dev/null || true
	report_release_blocker stable_release_stale "${rb_age}" "${rb_evidence}" || true
}

# --- Forward-merge retry (issue #10363) --------------------------------------
# A forward-merge-stable-to-main.yml run cancelled inside its checkout is not
# retried (its triggers are a push to stable and one dispatch), and while
# stable is not an ancestor of main the promote cycle refuses to promote.
# Called as `auto_release_forward_merge_retry || true`; it only logs and may
# dispatch, and never touches GITHUB_OUTPUT or the release decision.
#
# API audit (CLAUDE.md §14): the tick's own compare is tag...tip and its run
# lists cover the release gate, promote and mark-stable workflows, so none of
# them can say whether the tip is in main or a forward-merge is in flight.
auto_release_forward_merge_retry()
{
	# The forward-merge workflow hardcodes main for its checkout, merge and PR
	# base, so any other base here would never match it.
	local forward_merge_base_branch="main"
	local forward_merge_workflow_file="forward-merge-stable-to-main.yml"
	local fm_compare_json="" fm_compare_status="" fm_runs_json="" fm_active="" fm_cutoff="" fm_def=""
	local fm_pulls_json="" fm_candidates_tsv="" fm_pr_number="" fm_pr_head="" fm_pr_compare="" fm_seen=0 fm_carrying_pr=""
	if ! is_truthy "${AUTO_RELEASE_FORWARD_MERGE_RETRY_ENABLED}"; then
		echo "AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=disabled"
		return 0
	fi
	# The tip SHA, not the name: `stable` is both a branch and a tag.
	if ! fm_compare_json="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/compare/${forward_merge_base_branch}...${branch_tip}" 2>/dev/null)"; then
		echo "AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=skipped reason=read_failed lookup=compare stable=${branch_tip}"
		return 0
	fi
	fm_compare_status="$(printf '%s' "${fm_compare_json}" | jq -r '.status // empty | tostring' 2>/dev/null || true)"
	case "${fm_compare_status}" in
		behind|identical)
			echo "AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=not_needed stable=${branch_tip} base=${forward_merge_base_branch} compare=${fm_compare_status}"
			return 0
			;;
		ahead|diverged) ;;
		*)
			echo "AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=skipped reason=read_failed lookup=compare stable=${branch_tip}"
			return 0
			;;
	esac
	# Active forward-merge runs; wedged queued runs (issue #9473) do not count.
	fm_cutoff="$(zombie_queued_cutoff_epoch 2>/dev/null || echo 0)"
	[[ "${fm_cutoff}" =~ ^[0-9]+$ ]] || fm_cutoff=0
	fm_def="$(zombie_queued_jq_def 2>/dev/null || printf '%s' 'def is_wedged_queued($cutoff): false;')"
	if ! fm_runs_json="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/actions/workflows/${forward_merge_workflow_file}/runs?per_page=20" 2>/dev/null)" \
		|| ! fm_active="$(printf '%s' "${fm_runs_json}" | jq -r --argjson zq_cutoff "${fm_cutoff}" "${fm_def}"'if (.workflow_runs | type) != "array" then error("no runs") else [.workflow_runs[] | select(.status == "queued" or .status == "in_progress" or .status == "waiting" or .status == "requested" or .status == "pending") | select(is_wedged_queued($zq_cutoff) | not)] | length end' 2>/dev/null)" \
		|| ! [[ "${fm_active}" =~ ^[0-9]+$ ]]; then
		echo "AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=skipped reason=read_failed lookup=runs stable=${branch_tip}"
		return 0
	fi
	if [ "${fm_active}" -gt 0 ]; then
		echo "AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=skipped reason=run_in_flight active_runs=${fm_active} stable=${branch_tip}"
		return 0
	fi
	# Open fallback PRs: the same filter as the workflow's own dedupe (a
	# same-repository head whose ref starts with auto/forward-merge-stable-),
	# so a fork PR with a matching name cannot suppress the retry.
	if ! fm_pulls_json="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/pulls?state=open&base=${forward_merge_base_branch}&per_page=100" --paginate 2>/dev/null)" \
		|| ! fm_candidates_tsv="$(printf '%s' "${fm_pulls_json}" | jq -rs --arg repo "${GITHUB_REPOSITORY}" '[.[] | if type == "array" then .[] else error("not a list") end] | .[] | select((.head.repo.full_name // "") == $repo and ((.head.ref // "") | tostring | startswith("auto/forward-merge-stable-"))) | "\(.number // "")\t\(.head.sha // "")"' 2>/dev/null)"; then
		echo "AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=skipped reason=read_failed lookup=pulls stable=${branch_tip}"
		return 0
	fi
	while IFS=$'\t' read -r fm_pr_number fm_pr_head; do
		[[ "${fm_pr_number}" =~ ^[1-9][0-9]*$ ]] || continue
		[[ "${fm_pr_head}" =~ ^[0-9a-f]{40}$ ]] || continue
		[ "${fm_seen}" -lt 5 ] || break
		fm_seen=$((fm_seen + 1))
		if [ "${fm_pr_head}" = "${branch_tip}" ]; then
			fm_carrying_pr="${fm_pr_number}"
			break
		fi
		# A merge-commit head (push_rejected fallback) or a resolver-pushed head
		# carries the tip when it is identical to or ahead of it. A failed
		# compare does not count: the workflow's own dedupe reuses such a PR.
		fm_pr_compare="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/compare/${branch_tip}...${fm_pr_head}" 2>/dev/null | jq -r '.status // empty | tostring' 2>/dev/null || true)" # gh-loop-ok: at most 5 candidate PRs, only when stable is not in main
		case "${fm_pr_compare}" in
			identical|ahead)
				fm_carrying_pr="${fm_pr_number}"
				break
				;;
		esac
	done <<< "${fm_candidates_tsv}"
	if [ -n "${fm_carrying_pr}" ]; then
		echo "AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=skipped reason=pr_open pr=${fm_carrying_pr} stable=${branch_tip}"
		return 0
	fi
	# Dispatch from the protected default branch: only its copy carries the
	# narrowed fetch, and no writer-controlled workflow copy runs (#4701).
	if gh_retry gh workflow run "${forward_merge_workflow_file}" \
		--repo "${GITHUB_REPOSITORY}" \
		--ref "refs/heads/${forward_merge_base_branch}" >/dev/null 2>&1; then
		echo "AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=dispatched stable=${branch_tip} base=${forward_merge_base_branch} compare=${fm_compare_status}"
	else
		echo "::warning::AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=dispatch_failed stable=${branch_tip} base=${forward_merge_base_branch}"
	fi
	return 0
}

# --- Pending-fixes line (issue #11681) ---------------------------------------
# Log-only: counts unreleased `fixed` changelog fragments in the checkout so a
# consumer failure streak can be matched to "fix pending release". Called as
# `auto_release_pending_fixes_report || true`; no API call, no GITHUB_OUTPUT.
auto_release_pending_fixes_report()
{
	local arpf_dir="changelog.d" arpf_file="" arpf_first="" arpf_base="" arpf_count=0
	local arpf_sorted="" arpf_ref="" arpf_list="" arpf_kept=0 arpf_truncated="" arpf_line=""
	local arpf_unknown="AUTO_RELEASE_PENDING_FIXES count=unknown refs=none"
	local -a arpf_refs=()
	if ! [ -d "${arpf_dir}" ] || ! [ -r "${arpf_dir}" ] || ! [ -x "${arpf_dir}" ]; then
		echo "${arpf_unknown}"
		return 0
	fi
	for arpf_file in "${arpf_dir}"/*.md; do
		# Regular files only: an unmatched glob, a FIFO or a device is skipped,
		# so the bounded read below cannot block.
		[ -f "${arpf_file}" ] || continue
		arpf_first=""
		{ IFS= read -r -n 64 arpf_first < "${arpf_file}"; } 2>/dev/null || true
		arpf_first="${arpf_first%$'\r'}"
		[ "${arpf_first}" = "<!-- changelog: fixed -->" ] || continue
		arpf_count=$((arpf_count + 1))
		arpf_base="${arpf_file##*/}"
		if [[ "${arpf_base}" =~ ^([0-9]{1,12})- ]]; then
			arpf_refs+=("$((10#${BASH_REMATCH[1]}))")
		fi
	done
	if [ "${#arpf_refs[@]}" -gt 0 ]; then
		if ! arpf_sorted="$(printf '%s\n' ${arpf_refs[@]+"${arpf_refs[@]}"} | sort -n -u)"; then
			echo "${arpf_unknown}"
			return 0
		fi
		while IFS= read -r arpf_ref; do
			[[ "${arpf_ref}" =~ ^[0-9]+$ ]] || continue
			if [ "${arpf_kept}" -ge 20 ]; then
				arpf_truncated=" truncated=true"
				break
			fi
			arpf_list+="${arpf_list:+,}${arpf_ref}"
			arpf_kept=$((arpf_kept + 1))
		done <<< "${arpf_sorted}"
	fi
	arpf_line="AUTO_RELEASE_PENDING_FIXES count=${arpf_count} refs=${arpf_list:-none}${arpf_truncated}"
	if [[ "${arpf_line}" =~ ^AUTO_RELEASE_PENDING_FIXES\ count=[0-9]+\ refs=([0-9]+(,[0-9]+)*|none)(\ truncated=true)?$ ]]; then
		echo "${arpf_line}"
	else
		echo "${arpf_unknown}"
	fi
	return 0
}

if ! is_truthy "${AUTO_RELEASE_STABLE_ENABLED}"; then
	skip_release disabled
fi

# Pending-fixes line (issue #11681): log-only, printed before every skip or
# dispatch line past the kill switch; it never changes the decision.
auto_release_pending_fixes_report || true

# Stable rollback hold (#9342): after rollback-stable.yml moved the tag back,
# releasing the branch would re-ship the regression. `unknown`, a failing or
# missing helper and any unexpected output all skip (fail closed).
stable_hold_line="$(bash "${SCRIPT_DIR}/stable_hold.sh" read || true)"
case "${stable_hold_line}" in
	inactive) ;;
	"active "*)
		stable_hold_to="${stable_hold_line#active }"
		[[ "${stable_hold_to}" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || skip_release stable_hold_unknown
		echo "::warning::A stable rollback hold is active (stable rolled back to ${stable_hold_to}); a deliberate release clears it."
		skip_release stable_hold_active "to=${stable_hold_to}"
		;;
	*) skip_release stable_hold_unknown ;;
esac

branch_tip="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/git/ref/heads/${AUTO_RELEASE_STABLE_BRANCH}" | jq -r '.object.sha // empty')"
if ! [[ "${branch_tip}" =~ ^[0-9a-f]{40}$ ]]; then
	echo "::error::Could not resolve branch ${AUTO_RELEASE_STABLE_BRANCH} on ${GITHUB_REPOSITORY}."
	exit 1
fi

# Forward-merge retry (issue #10363): runs on every tick past the stable hold,
# including ticks that then skip with up_to_date.
auto_release_forward_merge_retry || true

# The stable tag is annotated (`git tag -a` in the release job), so the ref
# points at a tag object that must be dereferenced to its commit.
tag_ref_error_file="$(mktemp)"
tag_missing="false"
if ! tag_ref_json="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/git/ref/tags/${AUTO_RELEASE_STABLE_TAG}" 2>"${tag_ref_error_file}")"; then
	if grep -qE '(^|[^0-9])404([^0-9]|$)' "${tag_ref_error_file}"; then
		tag_ref_json=""
		tag_missing="true"
	else
		cat "${tag_ref_error_file}" >&2
		rm -f "${tag_ref_error_file}"
		skip_release guard_unavailable "lookup=tag:${AUTO_RELEASE_STABLE_TAG}"
	fi
fi
rm -f "${tag_ref_error_file}"
tag_object_type="$(printf '%s' "${tag_ref_json}" | jq -r '.object.type // empty' 2>/dev/null || true)"
tag_object_sha="$(printf '%s' "${tag_ref_json}" | jq -r '.object.sha // empty' 2>/dev/null || true)"
tag_commit=""
# Release-blocker staleness inputs, captured from responses this tick already
# reads (no extra API call): the annotated tag's tagger date, and the compare
# response's oldest unreleased commit date and base (tag) commit date.
tag_tagger_date=""
compare_oldest_commit_date=""
compare_base_commit_date=""
if [ "${tag_object_type}" = "tag" ] && [[ "${tag_object_sha}" =~ ^[0-9a-f]{40}$ ]]; then
	if ! tag_object_json="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/git/tags/${tag_object_sha}")" \
		|| ! tag_commit="$(printf '%s' "${tag_object_json}" | jq -er '.object.sha | select(test("^[0-9a-f]{40}$"))')"; then
		skip_release guard_unavailable "lookup=tag-object:${tag_object_sha}"
	fi
	tag_tagger_date="$(printf '%s' "${tag_object_json}" | jq -r '.tagger.date // empty | tostring' 2>/dev/null || true)"
elif [ "${tag_object_type}" = "commit" ]; then
	tag_commit="${tag_object_sha}"
fi
if [ -z "${tag_commit}" ]; then
	if [ "${tag_missing}" = "true" ]; then
		echo "::warning::Tag ${AUTO_RELEASE_STABLE_TAG} does not exist on ${GITHUB_REPOSITORY}; treating the branch as unreleased."
	else
		skip_release guard_unavailable "lookup=tag:${AUTO_RELEASE_STABLE_TAG}"
	fi
fi

if [ "${branch_tip}" = "${tag_commit}" ]; then
	skip_release up_to_date "sha=${branch_tip}"
fi
if [[ "${tag_commit}" =~ ^[0-9a-f]{40}$ ]]; then
	# A differing tip only proves movement. Release only when the branch is
	# strictly ahead of the tag commit; a rewound or diverged branch would
	# retag consumers from history the release gate never validated.
	# One jq reduces the (possibly 250-commit) response to three lines: the
	# status, the oldest unreleased commit date and the base commit date.
	compare_fields="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/compare/${tag_commit}...${branch_tip}" | jq -r '(.status // "" | tostring), ([.commits[]?.commit.committer.date // empty | tostring] | min // ""), (.base_commit.commit.committer.date // "" | tostring) | gsub("[\\r\\n]"; "")')"
	{ IFS= read -r compare_status; IFS= read -r compare_oldest_commit_date; IFS= read -r compare_base_commit_date; } <<< "${compare_fields}" || true
	case "${compare_status}" in
		ahead) ;;
		identical) skip_release up_to_date "sha=${branch_tip}" ;;
		*)
			echo "::warning::${AUTO_RELEASE_STABLE_BRANCH} (${branch_tip}) is '${compare_status:-unknown}' relative to the ${AUTO_RELEASE_STABLE_TAG} tag commit (${tag_commit}); refusing to release a rewound or diverged branch."
			skip_release branch_not_ahead "sha=${branch_tip} tag=${tag_commit} status=${compare_status:-unknown}"
			;;
	esac
fi

runs_json="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/actions/workflows/${AUTO_RELEASE_STABLE_WORKFLOW_FILE}/runs?per_page=30")"
# Issue #9473: a queued run older than ZOMBIE_RUN_MAX_QUEUED_HOURS is wedged
# (zero jobs, cannot be cancelled) and does not count as in flight.
# stderr is kept so an invalid ZOMBIE_RUN_MAX_QUEUED_HOURS warning shows.
zq_cutoff="$(zombie_queued_cutoff_epoch || echo 0)"
[[ "${zq_cutoff}" =~ ^[0-9]+$ ]] || zq_cutoff=0
zq_def="$(zombie_queued_jq_def 2>/dev/null || printf '%s' 'def is_wedged_queued($cutoff): false;')"
zombie_queued_log_ignored auto_release_gate "${zq_cutoff}" <<< "${runs_json}"
# Stale-tip retry (issue #10344, see the header): leave out only the run that
# dispatched this tick, and only once its release job is verified failed.
stale_tip_excluded_run=""
if [ -n "${AUTO_RELEASE_STALE_TIP_RUN_ID}" ]; then
	stale_tip_reason=""
	stale_tip_shown="invalid"
	if ! [[ "${AUTO_RELEASE_STALE_TIP_RUN_ID}" =~ ^[1-9][0-9]{0,19}$ ]]; then
		stale_tip_reason="invalid_id"
	else
		stale_tip_shown="${AUTO_RELEASE_STALE_TIP_RUN_ID}"
		stale_tip_fields="$(printf '%s' "${runs_json}" | jq -r --arg id "${AUTO_RELEASE_STALE_TIP_RUN_ID}" '[.workflow_runs[]? | select(((.id // "") | tostring) == $id)] | first // empty | "\((.status // "") | tostring)\t\((.head_branch // "") | tostring)"' 2>/dev/null || true)"
		stale_tip_status=""
		stale_tip_branch=""
		IFS=$'\t' read -r stale_tip_status stale_tip_branch <<< "${stale_tip_fields}" || true
		if [ -z "${stale_tip_fields}" ]; then
			stale_tip_reason="not_listed"
		elif [ -z "${stale_tip_status}" ] || ! [[ " queued in_progress waiting requested pending " == *" ${stale_tip_status} "* ]]; then
			stale_tip_reason="not_active"
		elif [ "${stale_tip_branch}" != "${AUTO_RELEASE_STABLE_BRANCH}" ]; then
			stale_tip_reason="other_branch"
		else
			stale_tip_jobs=""
			if ! stale_tip_jobs="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/actions/runs/${AUTO_RELEASE_STALE_TIP_RUN_ID}/jobs?per_page=100" 2>/dev/null)" \
				|| ! printf '%s' "${stale_tip_jobs}" | jq -e '(.jobs | type) == "array"' >/dev/null 2>&1; then
				stale_tip_reason="jobs_unreadable"
			# The dispatch comes from the release job's own last step, so that
			# job is often still in_progress: a failed step of one of the two
			# steps that exit RELEASE_STALE_TIP also verifies it (later
			# publishing steps are skipped after a failure).
			elif printf '%s' "${stale_tip_jobs}" | jq -e '[.jobs[] | select(type == "object" and .name == "release")
				| select((.status == "completed" and .conclusion == "failure")
					or ([.steps[]? | select(type == "object" and .conclusion == "failure"
						and (((.name // "") | tostring) as $n | $n == "Assemble changelog fragments" or $n == "Tag version and update stable pointer"))] | length > 0))] | length > 0' >/dev/null 2>&1; then
				stale_tip_excluded_run="${AUTO_RELEASE_STALE_TIP_RUN_ID}"
			else
				stale_tip_reason="release_not_failed"
			fi
		fi
	fi
	if [ -n "${stale_tip_excluded_run}" ]; then
		echo "AUTO_RELEASE_STALE_TIP_RETRY outcome=excluded run=${stale_tip_excluded_run}"
	else
		echo "AUTO_RELEASE_STALE_TIP_RETRY outcome=not_excluded run=${stale_tip_shown} reason=${stale_tip_reason}"
	fi
fi
# Issue #10358: tip-scoped read of the gate's runs (branch=<stable>,
# head_sha=<tip>) for the per-tip checks: the failed-attempt budget,
# release_blocker_check_gate_failed and release_blocker_check_stale.
# Audited reads (§14): the shared `runs_json` page above must stay unfiltered,
# because active_count and the fixture cleanup need every branch. The
# runner-queue back-off (last_gate_run) and the runner-wait bound
# (rw_last_gate) select head_branch == <stable> but still read that shared
# page, so they degrade open when the stable runs fall off it (out of scope
# for issue #10358). The page holds only the 30 newest runs, so 30 newer
# gate_only runs on main pushed the tip's failed runs out of it and the tick
# re-dispatched. The promote and
# legacy lists below are other workflows. No existing call answers a per-tip
# question, so one bounded filtered read is added. A failed read or a body
# without a workflow_runs array leaves tip_runs_ok=false, and the tick fails
# closed below.
tip_runs_json=""
tip_runs_ok="false"
if [[ "${branch_tip}" =~ ^[0-9a-f]{40}$ ]]; then
	if tip_runs_json="$(gh_retry gh api -X GET "repos/${GITHUB_REPOSITORY}/actions/workflows/${AUTO_RELEASE_STABLE_WORKFLOW_FILE}/runs" -f branch="${AUTO_RELEASE_STABLE_BRANCH}" -f head_sha="${branch_tip}" -f per_page=100)" \
		&& printf '%s' "${tip_runs_json}" | jq -e '(.workflow_runs | type) == "array"' >/dev/null 2>&1; then
		tip_runs_ok="true"
	else
		# stderr from gh_retry is not redirected, so the cause of a failed
		# read shows before the guard_unavailable skip lines.
		tip_runs_json=""
	fi
fi
# Any branch: the gate's e2e-smoke-test job runs under a per-repository
# cancel-in-progress group, so dispatching a stable gate while the promote
# cycle's gate_only run on main is active would cancel that run.
active_count="$(printf '%s' "${runs_json}" | jq -r --argjson zq_cutoff "${zq_cutoff}" "${zq_def}"'[.workflow_runs[]? | select(.status == "queued" or .status == "in_progress" or .status == "waiting" or .status == "requested" or .status == "pending") | select(is_wedged_queued($zq_cutoff) | not)] | length')"
# The verified stale-tip run was counted above: it is listed active, and a run
# whose release job already completed is not a wedged zero-job queued run.
if [ -n "${stale_tip_excluded_run}" ] && [[ "${active_count}" =~ ^[0-9]+$ ]] && [ "${active_count}" -gt 0 ]; then
	active_count=$((active_count - 1))
fi
# The gate-runs endpoint above cannot report a promotion that has moved
# `stable` but has not dispatched its gate yet, so this requires a separate
# workflow-scoped read.
promote_runs_json="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/actions/workflows/promote-main-to-stable.yml/runs?per_page=30")"
# Any event: a scheduled cycle tick is about to dispatch (or is waiting on)
# its own gate run, which the group above would otherwise cancel.
zombie_queued_log_ignored auto_release_promote "${zq_cutoff}" <<< "${promote_runs_json}"
promote_active_count="$(printf '%s' "${promote_runs_json}" | jq -r --argjson zq_cutoff "${zq_cutoff}" "${zq_def}"'[.workflow_runs[]? | select(.status == "queued" or .status == "in_progress" or .status == "waiting" or .status == "requested" or .status == "pending") | select(is_wedged_queued($zq_cutoff) | not)] | length')"
active_count=$((active_count + promote_active_count))
# The legacy manual release path (mark-stable.yml) also writes refs/tags/stable.
legacy_runs_json="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/actions/workflows/mark-stable.yml/runs?per_page=30")"
zombie_queued_log_ignored auto_release_legacy "${zq_cutoff}" <<< "${legacy_runs_json}"
legacy_active_count="$(printf '%s' "${legacy_runs_json}" | jq -r --argjson zq_cutoff "${zq_cutoff}" "${zq_def}"'[.workflow_runs[]? | select(.status == "queued" or .status == "in_progress" or .status == "waiting" or .status == "requested" or .status == "pending") | select(is_wedged_queued($zq_cutoff) | not)] | length')"
active_count=$((active_count + legacy_active_count))
if [ "${active_count}" -gt 0 ]; then
	release_blocker_check_in_flight || true
	release_blocker_check_stale || true
	skip_release release_in_flight "active_runs=${active_count}"
fi
# Promote-cycle hold (issue #11980, D1): while a promote cycle is proving main
# (an open issue carries PROMOTE_CYCLE_TRACKING_LABEL), a patch release would
# move stable under the cycle and its promotion would be abandoned. Fail
# closed like every other guard: a skipped tick costs at most 6 hours, and the
# stale reporter still runs, so a cycle that holds too long is surfaced.
# API audit (§14): no issues read exists in this script; the only issue query
# is the fixture cleanup's search/issues, which has a different scope and runs
# later. One read is added here, only when stable is ahead of its tag and no
# release run is in flight; pull requests are left out.
promote_cycle_hold_label_encoded="$(jq -rn --arg l "${PROMOTE_CYCLE_TRACKING_LABEL}" '$l | @uri' 2>/dev/null || true)"
if [ -z "${promote_cycle_hold_label_encoded}" ]; then
	release_blocker_check_stale || true
	skip_release guard_unavailable "lookup=promote_cycle_issues"
fi
promote_cycle_hold_numbers=""
if ! promote_cycle_hold_json="$(gh_retry gh api "repos/${GITHUB_REPOSITORY}/issues?labels=${promote_cycle_hold_label_encoded}&state=open&per_page=100" 2>/dev/null)" \
	|| ! promote_cycle_hold_numbers="$(printf '%s' "${promote_cycle_hold_json}" | jq -r 'if type == "array" then [.[] | select(type == "object" and (has("pull_request") | not)) | .number | select(type == "number")] | sort | unique | map(tostring) | join(",") else error("not a list") end' 2>/dev/null)"; then
	release_blocker_check_stale || true
	skip_release guard_unavailable "lookup=promote_cycle_issues"
fi
if [ -n "${promote_cycle_hold_numbers}" ]; then
	promote_cycle_hold_shown="$(printf '%s' "${promote_cycle_hold_numbers}" | tr ',' '\n' | grep -E '^[0-9]+$' | head -n 10 | paste -sd, - || true)"
	release_blocker_check_stale || true
	skip_release promote_cycle_in_flight "tracking_issues=${promote_cycle_hold_shown}"
fi
# Issue #10358: without the tip-scoped list the failed-attempt budget cannot be
# counted, so the tick does not dispatch (fail closed; a skipped tick costs at
# most 6 hours). The stale reporter prints its guard_unavailable line first.
if [ "${tip_runs_ok}" != "true" ]; then
	release_blocker_check_stale || true
	skip_release guard_unavailable "lookup=gate_runs_on_tip sha=${branch_tip}"
fi
# Restrict to runs on the stable branch: the promote cycle runs the same
# workflow in gate_only mode on the default branch, and when the two branches
# share a tip a failed smoke gate there must not read as a failed release.
# `cancelled` is deliberately not counted: a cancelled gate proved nothing
# (concurrency, a runner loss, an operator), so the next tick simply tries
# again instead of spending an attempt.
failed_attempts_on_tip="$(printf '%s' "${tip_runs_json}" | jq -r --arg sha "${branch_tip}" --arg branch "${AUTO_RELEASE_STABLE_BRANCH}" '[.workflow_runs[]? | select(.status == "completed" and .head_sha == $sha and .head_branch == $branch and (.conclusion == "failure" or .conclusion == "timed_out" or .conclusion == "startup_failure"))] | length')"
[[ "${failed_attempts_on_tip}" =~ ^[0-9]+$ ]] || failed_attempts_on_tip=0
if [ "${failed_attempts_on_tip}" -ge "${AUTO_RELEASE_STABLE_MAX_ATTEMPTS}" ]; then
	last_conclusion_on_tip="$(printf '%s' "${tip_runs_json}" | jq -r --arg sha "${branch_tip}" --arg branch "${AUTO_RELEASE_STABLE_BRANCH}" '[.workflow_runs[]? | select(.status == "completed" and .head_sha == $sha and .head_branch == $branch and (.conclusion == "failure" or .conclusion == "timed_out" or .conclusion == "startup_failure"))] | sort_by(.created_at) | last | .conclusion // empty')"
	echo "::warning::${AUTO_RELEASE_STABLE_WORKFLOW_FILE} already failed ${failed_attempts_on_tip} time(s) on ${AUTO_RELEASE_STABLE_BRANCH}@${branch_tip} (last '${last_conclusion_on_tip}', budget ${AUTO_RELEASE_STABLE_MAX_ATTEMPTS}); not re-dispatching until the branch moves or a human re-runs the gate."
	release_blocker_check_gate_failed || true
	release_blocker_check_stale || true
	skip_release last_gate_failed "sha=${branch_tip} conclusion=${last_conclusion_on_tip} attempts=${failed_attempts_on_tip} max=${AUTO_RELEASE_STABLE_MAX_ATTEMPTS}"
fi
if [ "${failed_attempts_on_tip}" -gt 0 ]; then
	echo "Retrying ${AUTO_RELEASE_STABLE_WORKFLOW_FILE} on ${AUTO_RELEASE_STABLE_BRANCH}@${branch_tip}: ${failed_attempts_on_tip} failed attempt(s) so far, budget ${AUTO_RELEASE_STABLE_MAX_ATTEMPTS}."
fi

# Fixture cleanup before a retry (see the header). Runs before the back-off
# below, so a tick that waits for the queue still takes the previous cycle's
# fixtures out of it. Never fails or blocks the dispatch decision.
auto_release_cleanup_previous_fixtures()
{
	local done_run_ids fixture_login fixture_kind fixture_query fixture_search_json fixture_page fixture_rows=""
	local fixture_number fixture_type fixture_run fixture_closed=0 fixture_failed=0 fixture_skipped=0
	# Completed gate runs that did not succeed, from the listing already read.
	done_run_ids="$(printf '%s' "${runs_json}" | jq -r '[.workflow_runs[]? | select(.status == "completed" and (.conclusion // "") != "success") | .id | select(type == "number") | tostring] | join(" ")' 2>/dev/null || true)"
	if [ -z "${done_run_ids}" ]; then
		return 0
	fi
	# Only fixtures this token's login wrote: the gate files them with the
	# same token, and the qualifier keeps other people's `E2E` issues out of
	# the one page each search reads.
	fixture_login="$(gh_retry gh api user --jq '.login // ""' 2>/dev/null || true)"
	if ! [[ "${fixture_login}" =~ ^[A-Za-z0-9][A-Za-z0-9-]*(\[bot\])?$ ]]; then
		echo "::warning::AUTO_RELEASE_FIXTURE_CLEANUP outcome=read_failed lookup=user"
		return 0
	fi
	for fixture_kind in issue pull-request; do
		fixture_query="repo:${GITHUB_REPOSITORY} is:${fixture_kind} is:open in:title \"[E2E\" author:${fixture_login} -label:ai:orchestrator-tracking -label:ai:orchestrator-managed"
		if ! fixture_search_json="$(gh_retry gh api -X GET search/issues -f q="${fixture_query}" -f per_page=100 2>/dev/null)" \
			|| ! fixture_page="$(printf '%s' "${fixture_search_json}" | jq -r --arg login "${fixture_login}" 'if (.items | type) != "array" then error("no items") else .items[] end | select((.title // "") | startswith("[E2E ")) | select((.user.login // "") == $login) | select([.labels[]?.name] | (index("ai:orchestrator-tracking") == null and index("ai:orchestrator-managed") == null)) | [(.number | tostring), (if .pull_request then "pr" else "issue" end), ((.title // "") | (capture("\\(run (?<id>[1-9][0-9]{4,19})\\)") // capture("E2E Orchestrate Smoke (?<id>[1-9][0-9]{4,19})") // {id: "-"}) | .id)] | @tsv' 2>/dev/null)"; then
			echo "::warning::AUTO_RELEASE_FIXTURE_CLEANUP outcome=read_failed lookup=search kind=${fixture_kind}"
			return 0
		fi
		if [ -n "${fixture_page}" ]; then
			fixture_rows+="${fixture_page}"$'\n'
		fi
	done
	while IFS=$'\t' read -r fixture_number fixture_type fixture_run; do
		[[ "${fixture_number}" =~ ^[1-9][0-9]*$ ]] || continue
		[[ "${fixture_run}" =~ ^[1-9][0-9]*$ ]] || continue
		# Only a fixture of a gate run this listing shows as finished and not
		# successful; a running gate still owns its fixtures.
		case " ${done_run_ids} " in
			*" ${fixture_run} "*) ;;
			*) continue ;;
		esac
		if [ "$((fixture_closed + fixture_failed))" -ge "${AUTO_RELEASE_STABLE_FIXTURE_CLEANUP_MAX}" ]; then
			fixture_skipped=$((fixture_skipped + 1))
			continue
		fi
		# No comment is posted: eleven workflows start on issue_comment, and
		# this runs when the queue is already deep. The log line is the record.
		if [ "${fixture_type}" = "pr" ]; then
			if ! gh_retry gh api -X PATCH "repos/${GITHUB_REPOSITORY}/pulls/${fixture_number}" -f state=closed >/dev/null 2>&1; then
				fixture_failed=$((fixture_failed + 1))
				echo "::warning::AUTO_RELEASE_FIXTURE_CLEANUP outcome=close_failed number=${fixture_number} type=${fixture_type} gate_run=${fixture_run}"
				continue
			fi
		elif ! gh_retry gh api -X PATCH "repos/${GITHUB_REPOSITORY}/issues/${fixture_number}" -f state=closed -f state_reason=not_planned >/dev/null 2>&1; then
			fixture_failed=$((fixture_failed + 1))
			echo "::warning::AUTO_RELEASE_FIXTURE_CLEANUP outcome=close_failed number=${fixture_number} type=${fixture_type} gate_run=${fixture_run}"
			continue
		fi
		fixture_closed=$((fixture_closed + 1))
		echo "AUTO_RELEASE_FIXTURE_CLEANUP outcome=closed number=${fixture_number} type=${fixture_type} gate_run=${fixture_run}"
	done <<< "${fixture_rows}"
	echo "AUTO_RELEASE_FIXTURE_CLEANUP outcome=done closed=${fixture_closed} failed=${fixture_failed} skipped=${fixture_skipped}"
	return 0
}
if is_truthy "${AUTO_RELEASE_STABLE_FIXTURE_CLEANUP_ENABLED}"; then
	auto_release_cleanup_previous_fixtures || true
fi

# The gate is still dispatched after a stable_release_stale report. It runs
# before the runner-queue back-off, so a runner_queue_deep skip reports too.
release_blocker_check_stale || true

# Runner-queue back-off (see the header). The newest completed stable gate run
# that was not cancelled decides: a cancelled gate proved nothing either way.
last_gate_run="$(printf '%s' "${runs_json}" | jq -r --arg branch "${AUTO_RELEASE_STABLE_BRANCH}" '[.workflow_runs[]? | select(.status == "completed" and .head_branch == $branch and (.conclusion // "") != "cancelled" and (.conclusion // "") != "skipped")] | sort_by(.created_at) | last | if . == null then "" else "\(.id)\t\(.conclusion // "-")\t\((.updated_at // "") | (try fromdateiso8601 catch 0))" end' 2>/dev/null || true)"
IFS=$'\t' read -r last_gate_run_id last_gate_conclusion last_gate_ended_epoch <<< "${last_gate_run}" || true
if [ "${AUTO_RELEASE_STABLE_MAX_QUEUED_RUNS}" -gt 0 ] && [[ "${last_gate_run_id:-}" =~ ^[1-9][0-9]*$ ]] \
	&& { [ "${last_gate_conclusion:-}" = "failure" ] || [ "${last_gate_conclusion:-}" = "timed_out" ]; }; then
	now_epoch="$(date -u +%s)"
	[[ "${last_gate_ended_epoch:-}" =~ ^[0-9]+$ ]] || last_gate_ended_epoch=0
	last_gate_age_hours=$(( (now_epoch - last_gate_ended_epoch) / 3600 ))
	if [ "${last_gate_ended_epoch}" -eq 0 ] || [ "${last_gate_age_hours}" -lt 0 ]; then
		# No readable end time: the failure cannot be dated, so do not hold a
		# release on it.
		echo "AUTO_RELEASE_QUEUE_CHECK outcome=not_recent last_run=${last_gate_run_id} last_age_hours=unknown window_hours=${AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS}"
	elif [ "${last_gate_age_hours}" -ge "${AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS}" ]; then
		# The failure is older than the window: one cycle may test the queue again.
		echo "AUTO_RELEASE_QUEUE_CHECK outcome=not_recent last_run=${last_gate_run_id} last_age_hours=${last_gate_age_hours} window_hours=${AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS}"
	else
		# Issue #10032: queued= is the live count (wedged runs older than
		# ZOMBIE_RUN_MAX_QUEUED_HOURS left out); wedged= is the part left out.
		queue_counts=""
		queue_counts_rc=0
		queued_runs=""
		queued_wedged_runs=""
		queue_counts="$(zombie_queued_live_count "${GITHUB_REPOSITORY}" "${AUTO_RELEASE_STABLE_MAX_QUEUED_RUNS}" "${zq_cutoff:-}")" || queue_counts_rc=$?
		if [ "${queue_counts_rc}" -eq 0 ]; then
			IFS=$'\t' read -r queued_runs queued_wedged_runs <<< "${queue_counts}" || true
		fi
		if [ "${queue_counts_rc}" -eq 2 ]; then
			echo "::warning::AUTO_RELEASE_QUEUE_CHECK outcome=read_failed lookup=wedged_runs last_run=${last_gate_run_id} — dispatching without the runner-queue back-off."
		elif [ "${queue_counts_rc}" -ne 0 ] || ! [[ "${queued_runs}" =~ ^[0-9]+$ ]] || ! [[ "${queued_wedged_runs}" =~ ^[0-9]+$ ]]; then
			echo "::warning::AUTO_RELEASE_QUEUE_CHECK outcome=read_failed lookup=queued_runs last_run=${last_gate_run_id} — dispatching without the runner-queue back-off."
		elif [ "${queued_runs}" -ge "${AUTO_RELEASE_STABLE_MAX_QUEUED_RUNS}" ]; then
			echo "::warning::${AUTO_RELEASE_STABLE_WORKFLOW_FILE} run ${last_gate_run_id} ended '${last_gate_conclusion}' ${last_gate_age_hours} hour(s) ago and ${queued_runs} run(s) are queued now (limit ${AUTO_RELEASE_STABLE_MAX_QUEUED_RUNS}; ${queued_wedged_runs} wedged run(s) older than ZOMBIE_RUN_MAX_QUEUED_HOURS left out); not starting another gate cycle until the queue drains or the failure is ${AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS} hour(s) old."
			skip_release runner_queue_deep "sha=${branch_tip} queued=${queued_runs} wedged=${queued_wedged_runs} max=${AUTO_RELEASE_STABLE_MAX_QUEUED_RUNS} last_run=${last_gate_run_id} last_age_hours=${last_gate_age_hours} window_hours=${AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS}"
		else
			echo "AUTO_RELEASE_QUEUE_CHECK outcome=clear queued=${queued_runs} wedged=${queued_wedged_runs} max=${AUTO_RELEASE_STABLE_MAX_QUEUED_RUNS} last_run=${last_gate_run_id} last_age_hours=${last_gate_age_hours}"
		fi
	fi
fi

# Runner-wait check (issue #10037, see the header). Every exit above keeps
# priority; a skip here spends no attempt.
if [ "${RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES}" -eq 0 ]; then
	echo "AUTO_RELEASE_RUNNER_WAIT_CHECK outcome=disabled"
else
	# Bound (AD-2): the newest gate run on the stable branch, any status or
	# conclusion (cancelled included), from the listing already read.
	rw_last_gate="$(printf '%s' "${runs_json}" | jq -r --arg branch "${AUTO_RELEASE_STABLE_BRANCH}" '[.workflow_runs[]? | select(.head_branch == $branch)] | sort_by(.created_at) | last | if . == null then "" else "\(.id)\t\((.created_at // "") | (try (sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601) catch 0))" end' 2>/dev/null || true)"
	rw_last_run_id=""
	rw_last_created_epoch=""
	IFS=$'\t' read -r rw_last_run_id rw_last_created_epoch <<< "${rw_last_gate}" || true
	[[ "${rw_last_run_id:-}" =~ ^[1-9][0-9]*$ ]] || rw_last_run_id=""
	rw_last_age_hours="unknown"
	if [ -n "${rw_last_run_id}" ] && [[ "${rw_last_created_epoch:-}" =~ ^[1-9][0-9]*$ ]]; then
		rw_now_epoch="$(date -u +%s)"
		if [ "${rw_now_epoch}" -ge "${rw_last_created_epoch}" ]; then
			rw_last_age_hours=$(( (rw_now_epoch - rw_last_created_epoch) / 3600 ))
		fi
	fi
	# No stable-branch gate run in the listing (D6), or one at least a window
	# old: the bound is reached and the tick dispatches whatever the wait. An
	# undatable newest run is treated the same way (fail open).
	if [ -z "${rw_last_run_id}" ] || [ "${rw_last_age_hours}" = "unknown" ] \
		|| [ "${rw_last_age_hours}" -ge "${AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS}" ]; then
		echo "AUTO_RELEASE_RUNNER_WAIT_CHECK outcome=bound_reached last_run=${rw_last_run_id:-none} last_age_hours=${rw_last_age_hours} window_hours=${AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS}"
	else
		rw_result="$(release_gate_oldest_queued_wait "${GITHUB_REPOSITORY}" "${RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES}" "${zq_cutoff}" 2>/dev/null || true)"
		rw_outcome="$(printf '%s' "${rw_result}" | sed -n 's/^outcome=\([a-z_]*\) .*/\1/p' | head -n 1)"
		rw_oldest_min="$(printf '%s' "${rw_result}" | sed -n 's/.* oldest_queued_min=\([0-9]*\) .*/\1/p' | head -n 1)"
		# Issue #10181: `runs_unread=<n>` may follow `calls=`, so neither
		# pattern is anchored at the end of the line.
		rw_calls="$(printf '%s' "${rw_result}" | sed -n 's/.* calls=\([0-9]*\).*/\1/p' | head -n 1)"
		rw_runs_unread="$(printf '%s' "${rw_result}" | sed -n 's/.* runs_unread=\([0-9]*\).*/\1/p' | head -n 1)"
		[[ "${rw_runs_unread}" =~ ^[0-9]+$ ]] || rw_runs_unread=""
		if [ "${rw_outcome}" = "long" ] && [[ "${rw_oldest_min}" =~ ^[0-9]+$ ]] && [ "${rw_oldest_min}" -ge "${RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES}" ]; then
			echo "::warning::The oldest queued job of ${GITHUB_REPOSITORY} has waited ${rw_oldest_min} minute(s) for a runner (limit ${RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES}); not starting a gate cycle that would time out on the same wait."
			skip_release runner_wait_long "oldest_queued_min=${rw_oldest_min} max=${RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES} sha=${branch_tip} last_run=${rw_last_run_id} last_age_hours=${rw_last_age_hours} window_hours=${AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS}"
		elif [ "${rw_outcome}" = "short" ] || [ "${rw_outcome}" = "long" ]; then
			echo "AUTO_RELEASE_RUNNER_WAIT_CHECK outcome=clear max=${RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES} calls=${rw_calls:-0}${rw_runs_unread:+ runs_unread=${rw_runs_unread}}"
		else
			echo "::warning::AUTO_RELEASE_RUNNER_WAIT_CHECK outcome=read_failed calls=${rw_calls:-0} — dispatching without the runner-wait check."
		fi
	fi
fi

# Ready-PR check (issue #10344, see the header). Last before the dispatch: a
# ready pull request into the release branch is about to merge, and that merge
# would move the tip under a gate started now (RELEASE_STALE_TIP).
auto_release_ready_pr_check()
{
	local rp_owner="${GITHUB_REPOSITORY%%/*}" rp_name="${GITHUB_REPOSITORY#*/}" rp_query rp_json="" rp_rows="" rp_open="" rp_truncated="false"
	local rp_number rp_head rp_signal rp_epoch rp_now rp_age_min rp_max_min rp_ready=0
	local rp_nodes="[]" rp_page_nodes="" rp_after="" rp_page=0 rp_has_next="" rp_max_pages=4
	local -a rp_after_args=()
	if [ "${AUTO_RELEASE_STABLE_READY_PR_MAX_HOURS}" -eq 0 ]; then
		echo "AUTO_RELEASE_READY_PR_CHECK outcome=disabled"
		return 0
	fi
	# Signals per open pull request: the head commit's ai-review/head-gate
	# status, ai:ready-to-merge on the PR or on a linked issue (the pipeline
	# labels linked issues), and an armed auto-merge (GitHub merges it by
	# itself, without passing the merge hold). committedDate floors only the
	# head-gate time; label and auto-merge times are used as they are.
	# The labelled-event window is the newest 100 (GraphQL cannot filter by
	# label name), so heavy label churn rarely pushes the ai:ready-to-merge
	# event out; a label with no event in it still counts as undated.
	rp_query='query($owner: String!, $name: String!, $branch: String!, $after: String) { repository(owner: $owner, name: $name) { pullRequests(states: OPEN, baseRefName: $branch, first: 50, after: $after) { pageInfo { hasNextPage endCursor } nodes { number isDraft headRefOid autoMergeRequest { enabledAt } labels(first: 50) { nodes { name } } timelineItems(itemTypes: [LABELED_EVENT], last: 100) { nodes { ... on LabeledEvent { createdAt label { name } } } } closingIssuesReferences(first: 5) { nodes { labels(first: 50) { nodes { name } } timelineItems(itemTypes: [LABELED_EVENT], last: 100) { nodes { ... on LabeledEvent { createdAt label { name } } } } } } commits(last: 1) { nodes { commit { oid committedDate status { context(name: "ai-review/head-gate") { state createdAt } } } } } } } } }'
	# Bounded paging: at most rp_max_pages pages of 50 (one read each); past
	# that the listing is reported truncated and the pages read decide.
	while :; do
		rp_page=$((rp_page + 1))
		rp_after_args=()
		[ -z "${rp_after}" ] || rp_after_args=(-f after="${rp_after}")
		if ! rp_json="$(gh_retry gh api graphql -f query="${rp_query}" -f owner="${rp_owner}" -f name="${rp_name}" -f branch="${AUTO_RELEASE_STABLE_BRANCH}" ${rp_after_args[@]+"${rp_after_args[@]}"} 2>/dev/null)" \
			|| ! rp_page_nodes="$(printf '%s' "${rp_json}" | jq -ec '.data.repository.pullRequests.nodes | if type == "array" then . else error("no nodes") end' 2>/dev/null)" \
			|| ! rp_nodes="$(printf '%s\n%s\n' "${rp_nodes}" "${rp_page_nodes}" | jq -cs '.[0] + .[1]' 2>/dev/null)"; then
			echo "::warning::AUTO_RELEASE_READY_PR_CHECK outcome=read_failed page=${rp_page} — dispatching without the ready-PR check."
			return 0
		fi
		rp_has_next="$(printf '%s' "${rp_json}" | jq -r 'if .data.repository.pullRequests.pageInfo.hasNextPage == true then "true" else "false" end' 2>/dev/null || echo false)"
		[ "${rp_has_next}" = "true" ] || break
		rp_after="$(printf '%s' "${rp_json}" | jq -r '.data.repository.pullRequests.pageInfo.endCursor // empty | strings' 2>/dev/null || true)"
		if [ "${rp_page}" -ge "${rp_max_pages}" ] || ! [[ "${rp_after}" =~ ^[A-Za-z0-9+/=_:-]{1,200}$ ]]; then
			rp_truncated="true"
			echo "::warning::AUTO_RELEASE_READY_PR_CHECK listing truncated after ${rp_page} page(s); pull requests past it are not checked."
			break
		fi
	done
	rp_open="$(printf '%s' "${rp_nodes}" | jq -r 'length' 2>/dev/null || echo 0)"
	# One row per ready PR: number, head oid, signal, ready epoch ("-" when
	# no time is readable). Only numbers, SHAs and fixed tokens are printed.
	# The signal named is the newest, and its time is the ready epoch. Only
	# the head-gate time is floored at the head commit's committedDate (the
	# status is re-posted on the same head; label and auto-merge times are
	# fixed event timestamps and are never pulled back), so a review round
	# that re-posts the head-gate status on the same head cannot reset the
	# age, and the bound still ends the hold.
	rp_rows="$(printf '%s' "${rp_nodes}" | jq -r '
		# committedDate is a GitTimestamp in the committer offset (not UTC),
		# as in scripts/review_sweep_head_gate.sh gate_utc_ts: accept Z or
		# +HH:MM / -HH:MM (fraction dropped) and return a UTC epoch.
		def ts: try (if type == "string" then
			((capture("^(?<d>[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(\\.[0-9]+)?(?<z>Z|(?<s>[+-])(?<h>[0-9]{2}):?(?<m>[0-9]{2}))$")) // null) as $t
			| if $t == null then null
				else ((($t.d + "Z") | fromdateiso8601)
					- (if $t.z == "Z" then 0 else (($t.h | tonumber) * 3600 + ($t.m | tonumber) * 60) * (if $t.s == "-" then -1 else 1 end) end)) end
			else null end) catch null;
		def label_time: if ([.labels.nodes[]?.name] | index("ai:ready-to-merge")) != null
			then [([.timelineItems.nodes[]? | select((.label.name // "") == "ai:ready-to-merge") | (.createdAt | ts) | select(. != null)] | max)]
			else [] end;
		.[]? | select(type == "object" and (.isDraft != true))
		| select((.number | type) == "number" and ((.headRefOid // "") | tostring | test("^[0-9a-f]{40}$")))
		| (.commits.nodes[0].commit // {}) as $c
		| (($c.oid // "") == .headRefOid) as $on_head
		| (if $on_head then ($c.committedDate | ts) else null end) as $ct
		| (($c.status.context.createdAt // null) | ts) as $st
		| (if $on_head and ($c.status.context.state // "") == "SUCCESS"
			then [["head_gate", (if $st == null then null elif $ct == null then $st else ([$st, $ct] | min) end)]] else [] end) as $hg
		| ([(., (.closingIssuesReferences.nodes[]? | select(type == "object"))) | label_time[]]) as $lbs
		| (if ($lbs | length) > 0 then [["label", ($lbs | max)]] else [] end) as $lb
		| (if (.autoMergeRequest | type) == "object" then [["auto_merge", (.autoMergeRequest.enabledAt | ts)]] else [] end) as $am
		| ($hg + $lb + $am) as $sigs
		| select(($sigs | length) > 0)
		| ([$sigs[] | .[1] | select(. != null)] | max) as $newest
		| ((if $newest == null then null else [$sigs[] | select(.[1] == $newest)] | first end) // $sigs[0]) as $sig
		| $sig[1] as $ep
		| "\(.number)\t\(.headRefOid)\t\($sig[0])\t\(if $ep == null then "-" else ($ep | floor | tostring) end)"' 2>/dev/null)" || {
		echo "::warning::AUTO_RELEASE_READY_PR_CHECK outcome=read_failed — dispatching without the ready-PR check."
		return 0
	}
	rp_now="$(date -u +%s)"
	rp_max_min=$((AUTO_RELEASE_STABLE_READY_PR_MAX_HOURS * 60))
	while IFS=$'\t' read -r rp_number rp_head rp_signal rp_epoch; do
		[[ "${rp_number}" =~ ^[1-9][0-9]*$ ]] || continue
		rp_ready=$((rp_ready + 1))
		if ! [[ "${rp_epoch}" =~ ^[0-9]+$ ]] || [ "${rp_epoch}" -gt "${rp_now}" ]; then
			echo "AUTO_RELEASE_READY_PR_CHECK outcome=bound_reached pr=${rp_number} ready_age_hours=unknown max=${AUTO_RELEASE_STABLE_READY_PR_MAX_HOURS}"
			continue
		fi
		rp_age_min=$(( (rp_now - rp_epoch) / 60 ))
		if [ "${rp_age_min}" -lt "${rp_max_min}" ]; then
			echo "::warning::Pull request #${rp_number} into ${AUTO_RELEASE_STABLE_BRANCH} is ready to merge (${rp_signal}, ${rp_age_min} minute(s)); not starting a gate its merge would leave stale."
			skip_release ready_pr_pending "pr=${rp_number} head=${rp_head} signal=${rp_signal} ready_age_min=${rp_age_min} max_hours=${AUTO_RELEASE_STABLE_READY_PR_MAX_HOURS} sha=${branch_tip}"
		fi
		echo "AUTO_RELEASE_READY_PR_CHECK outcome=bound_reached pr=${rp_number} ready_age_hours=$((rp_age_min / 60)) max=${AUTO_RELEASE_STABLE_READY_PR_MAX_HOURS}"
	done <<< "${rp_rows}"
	echo "AUTO_RELEASE_READY_PR_CHECK outcome=clear open_prs=${rp_open} ready=${rp_ready} truncated=${rp_truncated}"
	return 0
}
auto_release_ready_pr_check || true

echo "Dispatching ${AUTO_RELEASE_STABLE_WORKFLOW_FILE} on ${AUTO_RELEASE_STABLE_BRANCH} (tip ${branch_tip}, tag at ${tag_commit:-none})."
# Fully qualified: `stable` is also a tag, and the release gate accepts
# only refs/heads/stable.
gh_retry gh workflow run "${AUTO_RELEASE_STABLE_WORKFLOW_FILE}" \
	--repo "${GITHUB_REPOSITORY}" \
	--ref "refs/heads/${AUTO_RELEASE_STABLE_BRANCH}"
echo "AUTO_RELEASE_DISPATCHED sha=${branch_tip}"
emit_output dispatched true
emit_output sha "${branch_tip}"
