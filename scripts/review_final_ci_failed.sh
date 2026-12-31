#!/usr/bin/env bash
# Send a PR whose final CI run failed back to review/autofix
# (cut-ci-runner-time Phase 4, docs/plans/cut-ci-runner-time-plan.md,
# Refs #9528).
#
# The full CI suite runs once per PR head, dispatched when review finished
# with that head (`_pr_ensure_final_ci` in scripts/pr_checks_lib.sh). When
# that run fails, nothing else would look at the head again: review already
# passed and the merge paths only refuse the red `lint`. This runs from the
# `final-ci-failed` job of .github/workflows/ci.yml (workflow_dispatch runs
# only, after `lint` failed). It posts one marker comment bound to the head,
#   <!-- ai:final-ci-failed:v1 pr=<n> head=<40-hex sha> -->
# and dispatches the PR's review workflow, which collects the failing
# check-runs as usual so the autofix can fix them; its new head then gets its
# own final run. A head that already carries the marker is left alone, and
# `_pr_ensure_final_ci` never re-dispatches CI for a head whose full run
# failed, so a head review cannot fix stays red instead of looping. A head
# whose only failed run is a delta run (issue #10916's delta-own hand-back
# below) is the exception: if the hand-back's review round leaves the head
# unchanged, `_pr_ensure_final_ci` still answers `dispatch delta_failed` and
# the head gets one full run (fail-open: a flaky own test is not left red);
# that run's failure finds this marker and ends `already_reported`.
#
# Env: REPOSITORY, PR_NUMBER, PR_HEAD_SHA (the head the run tested),
# FINAL_CI_FAILED_REDISPATCH_ENABLED (unset, empty or `true` = on; `false` =
# off; anything else = off with a warning), FINAL_CI_FAILED_RETRY_SLEEP_SECS
# (default 5, 0-60): wait between marker POST attempts. The review workflow
# is dispatched in the order scripts/review_freshness_ci_failed.sh uses
# (internal-review.yml first in this repository).
# API budget (§15): one `GET pulls/<n>` (the head is still the tested one), one
# paginated comments read (the marker check; no existing call in this job
# reads the PR's comments), one comment POST (up to
# 3 attempts) and one workflow dispatch (a failed dispatch tries the next
# review workflow name). Never fails the job.
# A failed sync-quick run (FINAL_CI_FAILED_SYNC_QUICK=true, the run's
# `sync_quick` input; scripts/ci_sync_quick.sh) is not sent back to review:
# it skipped the full suite on the dispatcher's word, so its failure may say
# nothing about the PR. It dispatches the head's full final run instead
# (FINAL_CI_FAILED_CI_WORKFLOW, default ci.yml), using the head ref from the
# same `GET pulls/<n>` read, and posts no marker. That full run is named
# `CI [pr:<n>]` without the suffix, so if it fails too the PR goes back to
# review as usual and the hand-off cannot loop.
# Failure inherited from a red base. Before the hand-back, the run is
# compared with the base branch's own CI
# (`scripts/ci_cancelled_rerun.py classify-inherited`): when the base's newest
# finished push or scheduled run is red and every failing test of this run is
# failing there too, in the same job and step, the failure says nothing about
# the pull request. This then posts no failed marker and dispatches nothing.
# It posts
#   <!-- ai:final-ci-inherited:v1 pr=<n> head=<40-hex sha> base_run=<id> -->
# once per head and logs `outcome=inherited_deferred reason=base_red
# base_run=<id> tests=<n>`. The review sweep's base-sync pass
# (scripts/review_final_ci_sweep.sh) waits while the base is red and, once it
# is green and the head is behind, updates the branch so the new head gets its
# own final run; a marked head it cannot sync is handed back to review by
# running this script with the switch off. Deferred only where that pass
# visits the head: shubhodeep1/coding-workflows, a same-repository head, a
# base with push CI (main, stable, orchestrator/project-*), with
# FINAL_CI_SWEEP_BASE_SYNC_ENABLED on and FINAL_CI_SWEEP_BASE_SYNC_MAX not 0.
# Any doubt (unreadable run, job or log; a cancelled job; a failing test the
# base run does not name; a classifier timeout of 100 s) keeps the hand-back.
# Issue #11340: the classifier compares up to 10 failed jobs within 20 log
# reads (INHERITED_MAX_FAILED_JOBS, INHERITED_MAX_LOG_READS in
# ci_cancelled_rerun.py). The 100 s limit is kept so classify-run (120 s) plus
# classify-inherited leave room in the job's 5-minute limit for the marker
# POST and the review dispatch; a slow read times out into the hand-back. When
# it answers `own reason=<token> inherited=<k>`,
# the hand-back comment carries one extra line before the unchanged marker,
#   Tests in this run that are also failing on `<base ref>`: inherited=<k>.
# and when the count is unknown no line is added (fail open).
# Switch: FINAL_CI_INHERITED_FAILURE_ENABLED (unset, empty or `true` = on;
# `false` = off; anything else = off with a warning). Extra API budget, only
# on a run that reached the hand-back: one base runs listing, two jobs GETs
# and one log GET per failed job and per matching base job (at most 20).

# Infra failures (docs/plans/final-ci-failure-ci-fix-plan.md Phase 1): before
# the marker POST, the run's attempt (FINAL_CI_FAILED_RUN_ID,
# FINAL_CI_FAILED_RUN_ATTEMPT, passed as `--attempt`) is classified on its
# own jobs with
# `scripts/ci_cancelled_rerun.py classify-run`, ignoring this job's own
# in-progress `final-ci-failed` job. A runner shutdown, action-resolution,
# checkout-fetch or abandoned-job verdict posts no marker and dispatches
# nothing (outcome=infra_rerun_deferred reason=<verdict>): the review sweep's
# "Re-run cancelled CI failed jobs once" step re-runs the failed jobs on its
# next tick, and a second failure (attempt 2) is handed back as usual. Any
# other verdict, a classifier error or timeout (120 s), attempt >= 2 (for
# these infra verdicts), or a switch off keeps the hand-back. Issue #12229: on attempt >= 2 the classifier
# runs only when the stale-workflow deferral below is allowed, and only its
# two verdicts are accepted there (infra and budget verdicts stay attempt-1
# only; a malformed attempt keeps the hand-back). Switches: FINAL_CI_FAILED_INFRA_RERUN_ENABLED
# (unset, empty or `true` = on; `false` = off; anything else = off with a
# warning) and CI_CANCELLED_AUTO_RERUN_ENABLED (parsed like the sweep: unset
# or `true` = on, anything else = the sweep never re-runs, so nothing is
# deferred). Only shubhodeep1/coding-workflows defers: the sweep's re-run
# runs nowhere else. The per-cause CI_*_RERUN_ENABLED switches
# are read by the classifier, as in the sweep. Extra API budget: one jobs GET
# plus at most 10 annotation GETs, only on a non-sync-quick run on the current
# head with no marker yet.
# Logs: REVIEW_FINAL_CI_FAILED pr=<n> head=<sha> outcome=redispatched|already_reported|superseded|disabled|invalid_input|read_failed|marker_failed|dispatch_failed|full_suite_dispatched|inherited_deferred|full_suite_dispatch_failed|infra_rerun_deferred|deferred|stale_workflow_sync_deferred|delta_own_tests_handback|delta_foreign_rerun_deferred|delta_foreign_handback [workflow=<file>] [current=<sha>] [reason=<verdict>] [base_run=<id>] [tests=<n>]
# `outcome=deferred reason=cancelled_jobs_rerun` (issue #10023) follows the
# `infra_rerun_deferred reason=abandoned` line: the failed attempt has no
# failed test, only cancelled jobs the classifier reports as abandoned (no
# timeout annotation), so the sweep's one re-run answers it and no hand-back
# is dispatched. A job cancelled at its timeout-minutes limit is `genuine`
# and is handed back as before, unless the stale-workflow rule below applies.
# Stale workflow file (issue #10093): a final CI run is dispatched on the PR
# head ref, so it runs the branch's own ci.yml and its `timeout-minutes`. When
# classify-run (given --stale-workflow-head/--stale-workflow-base) answers
# `stale_workflow_timeout` (`lint` failed only at its require step, every job
# it names was cancelled at its time limit with no failed step, and the
# base's ci.yml differs, with a higher limit for that job when both parse),
# this posts no failed marker and dispatches nothing. It posts
#   <!-- ai:final-ci-stale-workflow:v1 pr=<n> head=<40-hex sha> -->
# instead and logs outcome=stale_workflow_sync_deferred: this job only has
# `contents: read`, so the review sweep's base-sync pass
# (scripts/review_final_ci_sweep.sh) updates the branch from the base once
# (within FINAL_CI_SWEEP_BASE_SYNC_MAX) and the new head gets its own final
# CI run; when it cannot sync, the sweep runs this script again with the
# stale and infra switches off, which hands the head back as below. Deferred
# only in shubhodeep1/coding-workflows, for a same-repository head outside
# orchestrator/project-*, on any attempt (issue #12229: attempt 1 only
# before; the base sync is the cure whatever the attempt, and the newest
# attempt's jobs are read), with FINAL_CI_SWEEP_BASE_SYNC_ENABLED
# (default true; true/1/yes/on) on and FINAL_CI_SWEEP_BASE_SYNC_MAX (default
# 3) not 0: only there does the sweep's pass visit the head. Switch:
# FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED (unset, empty or `true` = on; `false` =
# off; anything else = off with a warning). The base ref comes from the same
# `GET pulls/<n>` read. Extra API budget: two contents GETs (ci.yml at the
# head and at the base) inside classify-run, only when every failure is such
# a time-limit cut-off, and one comment POST (up to 3 attempts). A failed
# stale-marker POST falls back to the hand-back.
# `outcome=stale_workflow_sync_deferred reason=stale_workflow_timeout` is the
# new outcome of the Logs: line above.
# Stale workflow definition (issue #11974): when the run's jobs stopped at
# "Verify the final-CI merge ref is current" because the PR head's ci.yml
# differs from the copy the tested merge tree carries (scripts/
# ci_final_merge_ref_fresh.sh, outcome=stale_workflow_definition, issue
# #11554), classify-run (same --stale-workflow-* values) answers
# `stale_workflow_definition`: every failed job stopped only at that step
# with that `::error::` text (or is `lint` at its require step), nothing was
# cancelled. Handled exactly like `stale_workflow_timeout` above, under the
# same conditions and switch (FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED): the
# stale-workflow marker (a lead sentence naming the verify step), no review
# dispatch, and `outcome=stale_workflow_sync_deferred
# reason=stale_workflow_definition`. The sweep's base-sync pass and the
# poller's `_stall_final_ci_stale_workflow_sync` fallback count against the
# same FINAL_CI_SWEEP_BASE_SYNC_MAX cap. Any doubt keeps the hand-back. Extra
# API budget: two contents GETs (head and base ci.yml, only once the step and
# annotation checks hold; equal blobs keep the hand-back); annotation reads
# stay within classify-run's limit of 10.
# Budget timeout (issue #10440): when every job `lint` names was cut off at
# its time limit (no failed step), the head and base ci.yml agree on that
# job's limit, and an open `ai:ci-budget` issue (Bot or OWNER/MEMBER/
# COLLABORATOR) carries `<!-- ai:ci-budget:v1 kind=job_duration
# subject=<job base name> -->` for each, classify-run answers
# `budget_timeout`. That is handled like the infra verdicts above
# (outcome=infra_rerun_deferred reason=budget_timeout, no marker, no review
# dispatch, the sweep re-runs the failed jobs once; a second timeout on
# attempt 2 is handed back). The stale-workflow verdict still wins. Needs
# the infra deferral on and CI_BUDGET_TIMEOUT_RERUN_ENABLED (unset, empty or
# `true` = on; `false` = off; anything else = off with a warning in the
# classifier), and a valid base ref; classify-run then also gets the
# --stale-workflow-* values even when the stale deferral is off (a stale
# answer is then ignored and the head handed back). The classifier's
# `CI_BUDGET_TIMEOUT_RERUN verdict=budget_timeout run=<id> jobs=<names>
# issues=<numbers> source=classify_run` line is forwarded to stderr when it
# matches its fixed shape. Extra API budget: one open-issues GET, only when
# every failure is a time-limit cut-off.
# Delta run failing only on the PR's own tests (issue #10916): a failed delta
# final CI run (FINAL_CI_FAILED_PR_DELTA=true, the run's `pr_delta` input on a
# run that is not sync-quick) normally dispatches the full suite like a
# sync-quick run. When `scripts/ci_cancelled_rerun.py classify-delta-own`
# answers `own_tests` (every failing test is defined on a `+` line of its own
# file's patch in the PR, of any of the PR's test patches for an id without a
# file, or lives in a test file the PR adds), the full run would fail the
# same way, so this logs `outcome=delta_own_tests_handback tests=<n>` and
# takes the normal hand-back path instead (trusted-marker check, failed
# marker, review dispatch, terminal `redispatched` / `already_reported`
# line). The inherited-from-base and
# infra checks are skipped there (the job's 5-minute budget; a test the PR
# adds cannot be red on the base; the verdict already needs plain test
# failures, and the sweep never re-runs a `[delta]` run). When that hand-back
# cannot record its marker (comments unreadable or unparseable, every marker
# POST failed) the full run is dispatched after all. Any other answer logs
#   REVIEW_FINAL_CI_DELTA_OWN pr=<n> head=<sha> outcome=full_run reason=<token>
# and dispatches the full run as before (any doubt keeps the full run). The
# reasons are the classifier's tokens plus disabled, fork_head, invalid_input,
# pull_unreadable and classifier_failed (a 120 s timeout or no parseable
# answer). Switch: FINAL_CI_DELTA_OWN_TEST_HANDBACK_ENABLED (unset, empty or
# `true` = on; `false` = off; anything else = off with a warning).
# `changed_files` comes from the same `GET pulls/<n>` read. Extra API budget,
# only on a failed delta run: one jobs GET, at most 4 job-log GETs and one
# `pulls/<n>/files` page per 100 changed files (at most 3).
# Delta run failing on a test the PR does not touch (issue #10925): with
# FINAL_CI_DELTA_FOREIGN_RERUN_ENABLED on as well (unset, empty or `true` =
# on; `false` = off; anything else = off with a warning), the delta check
# above calls `ci_cancelled_rerun.py classify-delta-foreign --base <base ref>`
# (150 s timeout) instead of classify-delta-own. Its #10916 answers are
# handled as above. On `foreign_test` it compares the failing tests with the
# base's newest finished push or scheduled CI run, which must be green (a
# green full-suite run vouches for every test; see classify-delta-foreign):
#   - `rerun` (attempt 1, every failing test passed there): no marker and no
#     dispatch; the job writes the fixed `::notice::` that
#     DELTA_FOREIGN_RERUN_NOTICE in ci_cancelled_rerun.py holds and logs
#       REVIEW_FINAL_CI_DELTA_FOREIGN pr=<n> head=<sha> outcome=rerun base_run=<id> tests=<n>
#     and the terminal `outcome=delta_foreign_rerun_deferred`. GitHub refuses
#     to re-run a run that is still in progress, so the re-run of the failed
#     jobs is sent by _pr_final_ci_delta_foreign_rerun (scripts/pr_checks_lib.sh)
#     once the run has finished: from _pr_ensure_final_ci, where it would
#     otherwise dispatch the full run, and from the merge-lease eligibility
#     check, before it would revoke the head with `final_ci_failed`.
#   - `handback` (attempt 2 or later, the same check, and every failing test
#     also failed on attempt 1, else `full_run reason=tests_changed`): logs
#     `REVIEW_FINAL_CI_DELTA_FOREIGN ... outcome=handback base_run=<id> tests=<n>`
#     and `outcome=delta_foreign_handback tests=<n>`, then takes the normal
#     hand-back (failed marker, review dispatch; a marker that cannot be
#     recorded dispatches the full run, as for #10916).
#   - anything else keeps the full run and logs the #10916 line
#     (`reason=foreign_test`) plus
#       REVIEW_FINAL_CI_DELTA_FOREIGN pr=<n> head=<sha> outcome=full_run reason=<token>
#     (`disabled` when only this switch is off).
# A rerun answer on any attempt but 1 also keeps the full run (loop guard:
# one re-run per head). Extra API budget, only on this path: one base runs
# listing, one base jobs GET and at most 4 base job-log GETs.

set -uo pipefail
# Signed job-token comments (run-volume plan item 15): route this script's
# gh comment calls through the shim even when no earlier step loaded it.
[ -z "${BASH_SOURCE[0]:-}" ] || AI_COMMENT_SIG_ACTIVATE_ONLY=1 source "$(dirname "${BASH_SOURCE[0]}")/gh_helpers.sh" >/dev/null 2>&1 || true

REVIEW_FINAL_CI_FAILED_MARKER_PREFIX="<!-- ai:final-ci-failed:v1"
REVIEW_FINAL_CI_STALE_WORKFLOW_MARKER_PREFIX="<!-- ai:final-ci-stale-workflow:v1"
REVIEW_FINAL_CI_INHERITED_MARKER_PREFIX="<!-- ai:final-ci-inherited:v1"
REVIEW_FINAL_CI_FAILED_SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

review_final_ci_failed_log()
{
	echo "REVIEW_FINAL_CI_FAILED pr=${PR_NUMBER:-?} head=${PR_HEAD_SHA:-?} outcome=$1${2:+ $2}"
}

# FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED (issue #10093): returns 0 when on.
# Unset, empty or `true` (any case) = on; `false` = off; anything else = off
# with a warning (the value is never echoed).
review_final_ci_failed_stale_workflow_enabled()
{
	local final_ci_stale_switch
	final_ci_stale_switch="$(printf '%s' "${FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
	case "${final_ci_stale_switch}" in
		''|true) return 0 ;;
		false) return 1 ;;
		*)
			echo "::warning::FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED has an unrecognised value; a final CI run cut off under an old workflow file is handed back to review. Use true or false." >&2
			return 1
			;;
	esac
}

# `review_final_ci_failed_infra_verdict [<base ref> <head ref> <head repo>]`
# Print the classify-run verdict when the run may be deferred to the sweep's
# re-run (infra verdicts, attempt 1 only) or base sync (`stale_workflow_timeout`,
# issue #10093; `stale_workflow_definition`, issue #11974; any attempt, issue
# #12229), or nothing when it must be handed back (fail toward the hand-back).
review_final_ci_failed_infra_verdict()
{
	local final_ci_stale_base="${1:-}" final_ci_stale_head_ref="${2:-}" final_ci_stale_head_repo="${3:-}"
	local final_ci_infra_switch final_ci_infra_verdict final_ci_infra_ok=true final_ci_stale_ok=false
	local final_ci_budget_ok=false final_ci_budget_switch final_ci_classify_output final_ci_budget_line
	local final_ci_budget_env=false
	local final_ci_stale_sweep_switch final_ci_stale_sweep_max
	local -a final_ci_stale_args=()
	final_ci_infra_switch="$(printf '%s' "${FINAL_CI_FAILED_INFRA_RERUN_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
	case "${final_ci_infra_switch}" in
		''|true) ;;
		false) final_ci_infra_ok=false ;;
		*)
			echo "::warning::FINAL_CI_FAILED_INFRA_RERUN_ENABLED has an unrecognised value; infra failures are handed back to review. Use true or false." >&2
			final_ci_infra_ok=false
			;;
	esac
	# Defer infra failures only where the sweep re-runs, with its switch
	# parsed the same way (unset = on, empty or anything but `true` = off).
	if [ "$(printf '%s' "${CI_CANCELLED_AUTO_RERUN_ENABLED-true}" | tr '[:upper:]' '[:lower:]')" != "true" ]; then
		final_ci_infra_ok=false
	fi
	# Defer a stale-workflow cut-off only where the sweep's base-sync pass
	# visits the head (issue #10093): a same-repository head outside
	# orchestrator/project-*, with the pass on and its cap above 0.
	if [[ "${final_ci_stale_base}" =~ ^[A-Za-z0-9._/-]+$ ]] && [[ "${final_ci_stale_base}" != *..* ]] \
		&& [[ "${final_ci_stale_base}" != -* ]] && [ "${final_ci_stale_head_repo}" = "${REPOSITORY}" ] \
		&& [ -n "${final_ci_stale_head_ref}" ] && [ "${final_ci_stale_head_ref}" != "-" ] \
		&& [[ "${final_ci_stale_head_ref}" != orchestrator/project-* ]] \
		&& review_final_ci_failed_stale_workflow_enabled; then
		final_ci_stale_sweep_switch="$(printf '%s' "${FINAL_CI_SWEEP_BASE_SYNC_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
		final_ci_stale_sweep_max="${FINAL_CI_SWEEP_BASE_SYNC_MAX:-3}"
		{ [[ "${final_ci_stale_sweep_max}" =~ ^[0-9]{1,2}$ ]] && [ "$((10#${final_ci_stale_sweep_max}))" -le 20 ]; } || final_ci_stale_sweep_max=3
		case "${final_ci_stale_sweep_switch}" in
			true|1|yes|on)
				[ "$((10#${final_ci_stale_sweep_max}))" -gt 0 ] && final_ci_stale_ok=true
				;;
		esac
	fi
	# Budget-timeout deferral (issue #10440): an infra verdict, so it needs
	# the infra deferral on, plus its own switch and a usable base ref.
	final_ci_budget_switch="$(printf '%s' "${CI_BUDGET_TIMEOUT_RERUN_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
	case "${final_ci_budget_switch}" in
		''|true|false) ;;
		*)
			echo "::warning::CI_BUDGET_TIMEOUT_RERUN_ENABLED has an unrecognised value; budget-timeout failures are handed back to review. Use true or false." >&2
			;;
	esac
	if [ "${final_ci_infra_ok}" = "true" ] && [[ "${final_ci_stale_base}" =~ ^[A-Za-z0-9._/-]+$ ]] \
		&& [[ "${final_ci_stale_base}" != *..* ]] && [[ "${final_ci_stale_base}" != -* ]] \
		&& { [ -z "${final_ci_budget_switch}" ] || [ "${final_ci_budget_switch}" = "true" ]; }; then
		final_ci_budget_ok=true
		final_ci_budget_env="${CI_BUDGET_TIMEOUT_RERUN_ENABLED:-true}"
	fi
	# Both deferrals exist only in the sweep's source repository. An empty or
	# malformed attempt keeps the hand-back.
	if [ "${REPOSITORY}" != "shubhodeep1/coding-workflows" ] \
		|| ! [[ "${FINAL_CI_FAILED_RUN_ID:-}" =~ ^[1-9][0-9]*$ ]] \
		|| ! [[ "${FINAL_CI_FAILED_RUN_ATTEMPT:-}" =~ ^[1-9][0-9]{0,3}$ ]]; then
		return 0
	fi
	# Issue #12229: the infra verdicts (budget_timeout included) defer only on
	# attempt 1, because the sweep's one re-run is spent after it. The
	# stale-workflow verdicts ask for a base sync, not a re-run, so the attempt
	# does not matter: a later attempt (e.g. the runner scaler's reroute to
	# GitHub-hosted runners) is classified on its own jobs for them only.
	if [ "${FINAL_CI_FAILED_RUN_ATTEMPT}" != "1" ]; then
		final_ci_infra_ok=false
		final_ci_budget_ok=false
		final_ci_budget_env=false
	fi
	if [ "${final_ci_infra_ok}" != "true" ] && [ "${final_ci_stale_ok}" != "true" ]; then
		return 0
	fi
	if [ "${final_ci_stale_ok}" = "true" ] || [ "${final_ci_budget_ok}" = "true" ]; then
		final_ci_stale_args=(--stale-workflow-head "${PR_HEAD_SHA}" --stale-workflow-base "${final_ci_stale_base}")
	fi
	# The classifier's budget class runs only when this deferral could use it
	# (no issues read, no budget line on a hand-back).
	final_ci_classify_output="$(CI_BUDGET_TIMEOUT_RERUN_ENABLED="${final_ci_budget_env}" PYTHONDONTWRITEBYTECODE=1 timeout 120 python3 "${REVIEW_FINAL_CI_FAILED_SCRIPT_DIR}/ci_cancelled_rerun.py" classify-run \
		--repo "${REPOSITORY}" --run-id "${FINAL_CI_FAILED_RUN_ID}" --attempt "${FINAL_CI_FAILED_RUN_ATTEMPT}" \
		--ignore-job final-ci-failed ${final_ci_stale_args[@]+"${final_ci_stale_args[@]}"} 2>/dev/null)"
	final_ci_infra_verdict="$(printf '%s\n' "${final_ci_classify_output}" | tail -n 1)"
	# Forward only the fixed-shape budget line (no workflow commands).
	while IFS= read -r final_ci_budget_line; do
		if [ "${final_ci_budget_ok}" = "true" ] && [[ "${final_ci_budget_line}" =~ ^CI_BUDGET_TIMEOUT_RERUN\ verdict=budget_timeout\ run=[0-9]+\ jobs=[A-Za-z0-9_.,-]+\ issues=[0-9,]+\ source=classify_run$ ]]; then
			printf '%s\n' "${final_ci_budget_line}" >&2
		fi
	done <<<"${final_ci_classify_output}"
	# Issue #11974: a stale workflow definition goes to the sweep's base sync
	# under the stale-workflow conditions. Kept out of the case below on
	# purpose: it is not an infra verdict, the merge lease does not hold on
	# it, and tests/test_merge_lease.py pins that case's words to the lease's.
	if [ "${final_ci_infra_verdict}" = "stale_workflow_definition" ]; then
		[ "${final_ci_stale_ok}" = "true" ] && printf '%s' "${final_ci_infra_verdict}"
		return 0
	fi
	# Issue #11419: _merge_lease_final_ci_infra_rerun_hold (scripts/pr_checks_lib.sh)
	# holds a lease holder on the same infra verdicts (budget_timeout only with
	# its switch and a valid base; never stale_workflow_timeout). Keep the two
	# lists equal: tests/test_merge_lease.py pins the parity.
	case "${final_ci_infra_verdict}" in
		budget_timeout)
			[ "${final_ci_budget_ok}" = "true" ] && printf '%s' "${final_ci_infra_verdict}"
			;;
		shutdown|action_resolution|checkout_fetch|abandoned)
			[ "${final_ci_infra_ok}" = "true" ] && printf '%s' "${final_ci_infra_verdict}"
			;;
		stale_workflow_timeout)
			[ "${final_ci_stale_ok}" = "true" ] && printf '%s' "${final_ci_infra_verdict}"
			;;
	esac
	return 0
}

# `review_final_ci_failed_post_stale_marker <base ref> [<reason>]`: posts the
# stale-workflow marker comment the sweep reads (issue #10093), up to 3
# attempts; returns 1 when every attempt failed. Reason
# `stale_workflow_definition` (issue #11974) changes only the lead sentence;
# the default keeps the time-limit text, and the marker line is the same.
review_final_ci_failed_post_stale_marker()
{
	local final_ci_stale_body final_ci_stale_attempt=1
	local final_ci_stale_sleep="${FINAL_CI_FAILED_RETRY_SLEEP_SECS:-5}"
	{ [[ "${final_ci_stale_sleep}" =~ ^[0-9]{1,2}$ ]] && [ "$((10#${final_ci_stale_sleep}))" -le 60 ]; } || final_ci_stale_sleep=5
	# The backticks are Markdown code spans, not command substitution.
	# shellcheck disable=SC2016
	final_ci_stale_body="$(printf '**The final CI run on head `%s` was cut off at a job time limit, and `%s` has a different `.github/workflows/ci.yml`.** A final CI run uses the workflow file of the branch it tests, so it ran under older job limits. The review sweep updates this branch from `%s` once and the new head gets its own final CI run; when it cannot, the PR goes back to review.\n\n%s pr=%s head=%s -->' \
		"${PR_HEAD_SHA:0:12}" "$1" "$1" "${REVIEW_FINAL_CI_STALE_WORKFLOW_MARKER_PREFIX}" "${PR_NUMBER}" "${PR_HEAD_SHA}")"
	if [ "${2:-}" = "stale_workflow_definition" ]; then
		# shellcheck disable=SC2016
		final_ci_stale_body="$(printf '**The final CI run on head `%s` stopped at "Verify the final-CI merge ref is current" because `%s` has a newer `.github/workflows/ci.yml`.** A final CI run uses the workflow file of the branch it tests, so it would test the base'"'"'s scripts against old expectations; this is not a defect in the PR. The review sweep updates this branch from `%s` once and the new head gets its own final CI run; when it cannot, the PR goes back to review.\n\n%s pr=%s head=%s -->' \
			"${PR_HEAD_SHA:0:12}" "$1" "$1" "${REVIEW_FINAL_CI_STALE_WORKFLOW_MARKER_PREFIX}" "${PR_NUMBER}" "${PR_HEAD_SHA}")"
	fi
	while [ "${final_ci_stale_attempt}" -le 3 ]; do
		if gh api -X POST "repos/${REPOSITORY}/issues/${PR_NUMBER}/comments" -f body="${final_ci_stale_body}" >/dev/null 2>&1; then
			return 0
		fi
		[ "${final_ci_stale_attempt}" -lt 3 ] && sleep "${final_ci_stale_sleep}"
		final_ci_stale_attempt=$((final_ci_stale_attempt + 1))
	done
	return 1
}

# FINAL_CI_INHERITED_FAILURE_ENABLED: returns 0 when on. Unset, empty or
# `true` (any case) = on; `false` = off; anything else = off with a warning
# (the value is never echoed).
review_final_ci_failed_inherited_enabled()
{
	local final_ci_inherited_switch
	final_ci_inherited_switch="$(printf '%s' "${FINAL_CI_INHERITED_FAILURE_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
	case "${final_ci_inherited_switch}" in
		''|true) return 0 ;;
		false) return 1 ;;
		*)
			echo "::warning::FINAL_CI_INHERITED_FAILURE_ENABLED has an unrecognised value; a failure inherited from a red base is sent back to review. Use true or false." >&2
			return 1
			;;
	esac
}

# `review_final_ci_failed_inherited_verdict <base ref> <head repo>`: prints
# `base_run=<id> tests=<n>` when the run failed only on tests the base's own
# red CI run fails too (see the header), `own inherited=<k>` when it did not
# but the classifier counted the overlap (issue #11340), and nothing
# otherwise. Never fails.
review_final_ci_failed_inherited_verdict()
{
	local final_ci_inherited_base="$1" final_ci_inherited_head_repo="$2"
	local final_ci_inherited_sweep_switch final_ci_inherited_sweep_max final_ci_inherited_out final_ci_inherited_wf
	review_final_ci_failed_inherited_enabled || return 0
	# The deferral exists only where the sweep's base-sync pass picks it up.
	[ "${REPOSITORY}" = "shubhodeep1/coding-workflows" ] || return 0
	[ "${final_ci_inherited_head_repo}" = "${REPOSITORY}" ] || return 0
	[[ "${FINAL_CI_FAILED_RUN_ID:-}" =~ ^[1-9][0-9]*$ ]] || return 0
	[[ "${FINAL_CI_FAILED_RUN_ATTEMPT:-}" =~ ^[1-9][0-9]{0,3}$ ]] || return 0
	[[ "${final_ci_inherited_base}" =~ ^(main|stable|orchestrator/project-[A-Za-z0-9._-]+)$ ]] || return 0
	final_ci_inherited_sweep_switch="$(printf '%s' "${FINAL_CI_SWEEP_BASE_SYNC_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
	case "${final_ci_inherited_sweep_switch}" in
		true|1|yes|on) ;;
		*) return 0 ;;
	esac
	final_ci_inherited_sweep_max="${FINAL_CI_SWEEP_BASE_SYNC_MAX:-3}"
	{ [[ "${final_ci_inherited_sweep_max}" =~ ^[0-9]{1,2}$ ]] && [ "$((10#${final_ci_inherited_sweep_max}))" -le 20 ]; } || final_ci_inherited_sweep_max=3
	[ "$((10#${final_ci_inherited_sweep_max}))" -gt 0 ] || return 0
	final_ci_inherited_wf="${FINAL_CI_FAILED_CI_WORKFLOW:-ci.yml}"
	[[ "${final_ci_inherited_wf}" =~ ^[A-Za-z0-9._-]+\.ya?ml$ ]] || return 0
	final_ci_inherited_out="$(PYTHONDONTWRITEBYTECODE=1 timeout 100 python3 "${REVIEW_FINAL_CI_FAILED_SCRIPT_DIR}/ci_cancelled_rerun.py" classify-inherited \
		--repo "${REPOSITORY}" --run-id "${FINAL_CI_FAILED_RUN_ID}" --attempt "${FINAL_CI_FAILED_RUN_ATTEMPT}" \
		--base "${final_ci_inherited_base}" --workflow "${final_ci_inherited_wf}" 2>/dev/null | tail -n 1)"
	if [[ "${final_ci_inherited_out}" =~ ^inherited\ (base_run=[1-9][0-9]*\ tests=[1-9][0-9]*)$ ]]; then
		printf '%s' "${BASH_REMATCH[1]}"
	elif [[ "${final_ci_inherited_out}" =~ ^own\ reason=[a-z_]+\ inherited=([0-9]{1,4})$ ]]; then
		printf 'own inherited=%s' "$((10#${BASH_REMATCH[1]}))"
	fi
	return 0
}

# `review_final_ci_failed_post_inherited_marker <base ref> <base run id>`:
# posts the inherited-failure marker comment the sweep reads, up to 3
# attempts; returns 1 when every attempt failed.
review_final_ci_failed_post_inherited_marker()
{
	local final_ci_inherited_body final_ci_inherited_attempt=1
	local final_ci_inherited_sleep="${FINAL_CI_FAILED_RETRY_SLEEP_SECS:-5}"
	{ [[ "${final_ci_inherited_sleep}" =~ ^[0-9]{1,2}$ ]] && [ "$((10#${final_ci_inherited_sleep}))" -le 60 ]; } || final_ci_inherited_sleep=5
	# The backticks are Markdown code spans, not command substitution.
	# shellcheck disable=SC2016
	final_ci_inherited_body="$(printf '**The final CI run on head `%s` failed only on tests that are already failing on `%s`** (base run %s/%s/actions/runs/%s). The failure is not from this pull request, so it is not sent back to review. Once CI on `%s` is green again, the review sweep updates this branch and the new head gets its own final CI run.\n\n%s pr=%s head=%s base_run=%s -->' \
		"${PR_HEAD_SHA:0:12}" "$1" "${GITHUB_SERVER_URL:-https://github.com}" "${REPOSITORY}" "$2" "$1" \
		"${REVIEW_FINAL_CI_INHERITED_MARKER_PREFIX}" "${PR_NUMBER}" "${PR_HEAD_SHA}" "$2")"
	while [ "${final_ci_inherited_attempt}" -le 3 ]; do
		if gh api -X POST "repos/${REPOSITORY}/issues/${PR_NUMBER}/comments" -f body="${final_ci_inherited_body}" >/dev/null 2>&1; then
			return 0
		fi
		[ "${final_ci_inherited_attempt}" -lt 3 ] && sleep "${final_ci_inherited_sleep}"
		final_ci_inherited_attempt=$((final_ci_inherited_attempt + 1))
	done
	return 1
}

# FINAL_CI_DELTA_OWN_TEST_HANDBACK_ENABLED (issue #10916): returns 0 when on.
# Unset, empty or `true` (any case) = on; `false` = off; anything else = off
# with a warning (the value is never echoed).
review_final_ci_failed_delta_own_enabled()
{
	local final_ci_delta_own_switch
	final_ci_delta_own_switch="$(printf '%s' "${FINAL_CI_DELTA_OWN_TEST_HANDBACK_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
	case "${final_ci_delta_own_switch}" in
		''|true) return 0 ;;
		false) return 1 ;;
		*)
			echo "::warning::FINAL_CI_DELTA_OWN_TEST_HANDBACK_ENABLED has an unrecognised value; a failed delta final CI run gets the full run. Use true or false." >&2
			return 1
			;;
	esac
}

# FINAL_CI_DELTA_FOREIGN_RERUN_ENABLED (issue #10925): returns 0 when on.
# Unset, empty or `true` (any case) = on; `false` = off; anything else = off
# with a warning (the value is never echoed).
review_final_ci_failed_delta_foreign_enabled()
{
	local final_ci_delta_foreign_switch
	final_ci_delta_foreign_switch="$(printf '%s' "${FINAL_CI_DELTA_FOREIGN_RERUN_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
	case "${final_ci_delta_foreign_switch}" in
		''|true) return 0 ;;
		false) return 1 ;;
		*)
			echo "::warning::FINAL_CI_DELTA_FOREIGN_RERUN_ENABLED has an unrecognised value; a failed delta final CI run on a test the PR does not touch gets the full run. Use true or false." >&2
			return 1
			;;
	esac
}

# `review_final_ci_failed_delta_own_verdict <head repo> <changed files> [<base ref>]`:
# prints `tests=<n>` when the failed delta run failed only on the PR's own
# tests (issue #10916), otherwise `reason=<token>`. With the delta-foreign
# switch on (issue #10925) it may also print `rerun=<tests>:<base run>`,
# `handback=<tests>:<base run>` or `foreign_full=<token>`. Never fails.
review_final_ci_failed_delta_own_verdict()
{
	local final_ci_delta_own_head_repo="$1" final_ci_delta_own_changed="$2" final_ci_delta_own_out
	local final_ci_delta_foreign_base="${3:-}"
	if ! review_final_ci_failed_delta_own_enabled; then
		printf 'reason=disabled'
		return 0
	fi
	if [ "${FINAL_CI_FAILED_PR_DELTA:-false}" != "true" ]; then
		printf 'reason=not_delta'
		return 0
	fi
	if [ "${final_ci_delta_own_head_repo}" != "${REPOSITORY}" ]; then
		printf 'reason=fork_head'
		return 0
	fi
	if ! [[ "${FINAL_CI_FAILED_RUN_ID:-}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${FINAL_CI_FAILED_RUN_ATTEMPT:-}" =~ ^[1-9][0-9]{0,3}$ ]]; then
		printf 'reason=invalid_input'
		return 0
	fi
	if ! [[ "${final_ci_delta_own_changed}" =~ ^[0-9]{1,5}$ ]]; then
		printf 'reason=pull_unreadable'
		return 0
	fi
	if review_final_ci_failed_delta_foreign_enabled; then
		# Issue #10925: one process runs the delta-own analysis and, on
		# `foreign_test`, the base comparison (the run's logs are read once).
		if ! [[ "${final_ci_delta_foreign_base}" =~ ^[A-Za-z0-9._/-]{1,200}$ ]] || [[ "${final_ci_delta_foreign_base}" == -* ]]; then
			final_ci_delta_foreign_base="none"
		fi
		final_ci_delta_own_out="$(PYTHONDONTWRITEBYTECODE=1 timeout 150 python3 "${REVIEW_FINAL_CI_FAILED_SCRIPT_DIR}/ci_cancelled_rerun.py" classify-delta-foreign \
			--repo "${REPOSITORY}" --run-id "${FINAL_CI_FAILED_RUN_ID}" --attempt "${FINAL_CI_FAILED_RUN_ATTEMPT}" \
			--pr "${PR_NUMBER}" --changed-files "$((10#${final_ci_delta_own_changed}))" \
			--base "${final_ci_delta_foreign_base}" 2>/dev/null | tail -n 1)"
	else
		final_ci_delta_own_out="$(PYTHONDONTWRITEBYTECODE=1 timeout 120 python3 "${REVIEW_FINAL_CI_FAILED_SCRIPT_DIR}/ci_cancelled_rerun.py" classify-delta-own \
			--repo "${REPOSITORY}" --run-id "${FINAL_CI_FAILED_RUN_ID}" --attempt "${FINAL_CI_FAILED_RUN_ATTEMPT}" \
			--pr "${PR_NUMBER}" --changed-files "$((10#${final_ci_delta_own_changed}))" 2>/dev/null | tail -n 1)"
	fi
	if [[ "${final_ci_delta_own_out}" =~ ^own_tests\ tests=([1-9][0-9]*)$ ]]; then
		printf 'tests=%s' "${BASH_REMATCH[1]}"
	elif [[ "${final_ci_delta_own_out}" =~ ^(rerun|handback)\ tests=([1-9][0-9]*)\ base_run=([1-9][0-9]*)$ ]]; then
		printf '%s=%s:%s' "${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}" "${BASH_REMATCH[3]}"
	elif [[ "${final_ci_delta_own_out}" =~ ^full_run\ reason=([a-z_]+)$ ]]; then
		printf 'foreign_full=%s' "${BASH_REMATCH[1]}"
	elif [[ "${final_ci_delta_own_out}" =~ ^not_own\ reason=([a-z_]+) ]]; then
		printf 'reason=%s' "${BASH_REMATCH[1]}"
	else
		printf 'reason=classifier_failed'
	fi
	return 0
}

# The full-suite dispatch itself. In coding-workflows, a ci.yml full run of a
# same-repository head (the only caller) may ask for runner-scaler droplets
# like _pr_ensure_final_ci's dispatch (self_hosted=true, issue #11421), subject
# to the same droplet overflow check (scripts/final_ci_overflow.sh).
# A ref whose ci.yml predates the input refuses it ("Unexpected inputs
# provided", no run created); that refusal is retried once without it.
# Sets final_ci_failed_self_hosted_note for the dispatched line.
review_final_ci_failed_full_run_dispatch()
{
	local fcfd_wf="$1" fcfd_ref="$2" fcfd_err="" fcfd_helper="${REVIEW_FINAL_CI_FAILED_SCRIPT_DIR}/final_ci_overflow.sh" fcfd_overflow="false"
	final_ci_failed_self_hosted_note=""
	if [ "${REPOSITORY}" = "shubhodeep1/coding-workflows" ] && { [ "${fcfd_wf}" = "ci.yml" ] || [ "${fcfd_wf}" = ".github/workflows/ci.yml" ]; }; then
		# A missing helper keeps the run hosted and says so, never silently.
		if [ ! -f "${fcfd_helper}" ]; then
			echo "REVIEW_FINAL_CI_FAILED pr=${PR_NUMBER} head=${PR_HEAD_SHA} overflow=hosted reason=helper_missing"
		elif bash "${fcfd_helper}" "${PR_NUMBER}" "${PR_HEAD_SHA}" REVIEW_FINAL_CI_FAILED; then
			fcfd_overflow="true"
		fi
	fi
	if [ "${fcfd_overflow}" = "true" ]; then
		if fcfd_err="$(gh workflow run "${fcfd_wf}" --repo "${REPOSITORY}" --ref "${fcfd_ref}" -f pr_number="${PR_NUMBER}" -f head_sha="${PR_HEAD_SHA}" -f self_hosted=true 2>&1 >/dev/null)"; then
			final_ci_failed_self_hosted_note=" self_hosted=true"
			return 0
		fi
		printf '%s' "${fcfd_err}" | grep -qF "Unexpected inputs provided" || return 1
		final_ci_failed_self_hosted_note=" self_hosted=dropped"
	fi
	gh workflow run "${fcfd_wf}" --repo "${REPOSITORY}" --ref "${fcfd_ref}" -f pr_number="${PR_NUMBER}" -f head_sha="${PR_HEAD_SHA}" >/dev/null 2>&1
}

# `review_final_ci_failed_mc_owned <actor> <base ref> <head repo>` (merge
# queue controller Phase 3, issue #12389; Refs #12239): 0, with one
# `MERGE_CONTROLLER_STANDDOWN actor=<actor> pr=<n>` line, when
# MERGE_CONTROLLER_MODE is `on` and _mc_owns (scripts/pr_checks_lib.sh,
# loaded from this script's directory only in that mode) says the controller
# owns PR_NUMBER at PR_HEAD_SHA. The caller then skips only its dispatch; the
# failure marker and analysis comment still post. 1 otherwise (off and shadow
# load nothing and make no call).
review_final_ci_failed_mc_owned()
{
	local fcf_mc_mode="${MERGE_CONTROLLER_MODE:-}"
	if [ -z "${fcf_mc_mode}" ]; then
		if [ "$(printf '%s' "${REPOSITORY:-}" | tr '[:upper:]' '[:lower:]')" = "shubhodeep1/coding-workflows" ]; then
			fcf_mc_mode="shadow"
		else
			fcf_mc_mode="off"
		fi
	fi
	[ "$(printf '%s' "${fcf_mc_mode}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" = "on" ] || return 1
	if ! declare -F _mc_owns >/dev/null 2>&1; then
		if ! declare -F gh_retry >/dev/null 2>&1 && [ -f "${REVIEW_FINAL_CI_FAILED_SCRIPT_DIR}/gh_helpers.sh" ]; then
			# shellcheck source=/dev/null
			source "${REVIEW_FINAL_CI_FAILED_SCRIPT_DIR}/gh_helpers.sh" >/dev/null 2>&1 || true
		fi
		# shellcheck source=/dev/null
		[ -f "${REVIEW_FINAL_CI_FAILED_SCRIPT_DIR}/pr_checks_lib.sh" ] \
			&& source "${REVIEW_FINAL_CI_FAILED_SCRIPT_DIR}/pr_checks_lib.sh" >/dev/null 2>&1
		declare -F _mc_owns >/dev/null 2>&1 || return 1
	fi
	PR_CHECKS_REPOSITORY="${PR_CHECKS_REPOSITORY:-${REPOSITORY:-}}" \
		_mc_owns "${2:-}" "${3:--}" - - "${PR_NUMBER:-}" "${PR_HEAD_SHA:-}" || return 1
	echo "MERGE_CONTROLLER_STANDDOWN actor=${1:-final_ci_failed} pr=${PR_NUMBER}"
	return 0
}

# `review_final_ci_failed_dispatch_full_run <head ref> <head repo>`: the
# full-suite dispatch a failed sync-quick or delta run gets. Issue #10916: a
# delta-own hand-back that cannot record its marker falls back to it too, so
# the head is never left with neither a hand-back nor a full run.
review_final_ci_failed_dispatch_full_run()
{
	local final_ci_failed_head_ref="$1" final_ci_failed_head_repo="$2" final_ci_failed_wf
	final_ci_failed_wf="${FINAL_CI_FAILED_CI_WORKFLOW:-ci.yml}"
	# Issue #12389: an owned PR's full suite is the controller's to dispatch.
	if review_final_ci_failed_mc_owned final_ci_failed_full_suite "${final_ci_failed_base_ref:-}" "${final_ci_failed_head_repo:--}"; then
		review_final_ci_failed_log merge_controller_owned "dispatch=full_suite"
		return 0
	fi
	if [[ "${final_ci_failed_wf}" =~ ^[A-Za-z0-9._-]+\.ya?ml$ ]] \
		&& [ "${final_ci_failed_head_repo}" = "${REPOSITORY}" ] \
		&& [[ "${final_ci_failed_head_ref}" =~ ^[A-Za-z0-9._/-]+$ ]] && [[ "${final_ci_failed_head_ref}" != *..* ]] && [[ "${final_ci_failed_head_ref}" != -* ]] \
		&& review_final_ci_failed_full_run_dispatch "${final_ci_failed_wf}" "${final_ci_failed_head_ref}"; then
		review_final_ci_failed_log full_suite_dispatched "workflow=${final_ci_failed_wf}${final_ci_failed_self_hosted_note}"
		return 0
	fi
	echo "::warning::Could not dispatch the full final CI run for PR #${PR_NUMBER} after its quick (sync-quick or delta) run failed; the next _pr_ensure_final_ci call dispatches it (a failed quick run does not count as the head's final result)."
	review_final_ci_failed_log full_suite_dispatch_failed "workflow=${final_ci_failed_wf}"
	return 0
}

review_final_ci_failed_main()
{
	local switch body comments_json marker_seen candidate

	switch="$(printf '%s' "${FINAL_CI_FAILED_REDISPATCH_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
	case "${switch}" in
		''|true) ;;
		false)
			review_final_ci_failed_log disabled
			return 0
			;;
		*)
			echo "::warning::FINAL_CI_FAILED_REDISPATCH_ENABLED has an unrecognised value; the PR is not sent back to review. Use true or false."
			review_final_ci_failed_log disabled "reason=invalid_switch"
			return 0
			;;
	esac

	if ! [[ "${REPOSITORY:-}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || [[ "${REPOSITORY}" == *..* ]] \
		|| ! [[ "${PR_NUMBER:-}" =~ ^[1-9][0-9]*$ ]] || ! [[ "${PR_HEAD_SHA:-}" =~ ^[0-9a-f]{40}$ ]]; then
		review_final_ci_failed_log invalid_input
		return 0
	fi

	# The PR must still be open at the head this run tested; a newer head gets
	# its own final run, so an old head is never sent back to review.
	local current_head="" current_pull final_ci_failed_head_ref="" final_ci_failed_head_repo=""
	local final_ci_failed_base_ref="" final_ci_failed_changed_files="" final_ci_delta_own_handback=false final_ci_delta_own_verdict=""
	local final_ci_delta_foreign_handback=false final_ci_delta_foreign_tests="" final_ci_delta_foreign_base_run=""
	current_pull="$(gh api "repos/${REPOSITORY}/pulls/${PR_NUMBER}" --jq 'if .state == "open" then "\(.head.sha // "") \(.head.ref // "-") \(.head.repo.full_name // "-") \(.base.ref // "-") \(.changed_files // "-")" else "closed - - - -" end' 2>/dev/null || echo "")"
	read -r current_head final_ci_failed_head_ref final_ci_failed_head_repo final_ci_failed_base_ref final_ci_failed_changed_files <<<"${current_pull}"
	if [ -z "${current_head}" ]; then
		echo "::warning::Could not read PR #${PR_NUMBER}; not sending it back to review this run."
		review_final_ci_failed_log read_failed
		return 0
	fi
	if [ "${current_head}" != "${PR_HEAD_SHA}" ]; then
		review_final_ci_failed_log superseded "current=${current_head}"
		return 0
	fi

	# Issue #10916: a failed delta run that failed only on the PR's own tests
	# takes the normal hand-back below instead of a full run.
	if [ "${FINAL_CI_FAILED_SYNC_QUICK:-false}" = "true" ] && [ "${FINAL_CI_FAILED_PR_DELTA:-false}" = "true" ]; then
		final_ci_delta_own_verdict="$(review_final_ci_failed_delta_own_verdict "${final_ci_failed_head_repo}" "${final_ci_failed_changed_files}" "${final_ci_failed_base_ref}")"
		if [[ "${final_ci_delta_own_verdict}" =~ ^tests=[1-9][0-9]*$ ]]; then
			final_ci_delta_own_handback=true
			review_final_ci_failed_log delta_own_tests_handback "${final_ci_delta_own_verdict}"
		elif [[ "${final_ci_delta_own_verdict}" =~ ^rerun=([1-9][0-9]*):([1-9][0-9]*)$ ]] && [ "${FINAL_CI_FAILED_RUN_ATTEMPT:-}" = "1" ]; then
			# Issue #10925: the failing tests pass on the base. GitHub refuses a
			# re-run of a run still in progress, so this notice records the
			# deferral and _pr_ensure_final_ci sends the re-run once the run has
			# finished. Keep the text equal to DELTA_FOREIGN_RERUN_NOTICE.
			final_ci_delta_foreign_tests="${BASH_REMATCH[1]}"
			final_ci_delta_foreign_base_run="${BASH_REMATCH[2]}"
			echo "::notice::The delta final CI run for PR #${PR_NUMBER} failed only on tests that pass on its base branch; the next final-CI check re-runs its failed jobs once instead of dispatching the full suite."
			echo "REVIEW_FINAL_CI_DELTA_FOREIGN pr=${PR_NUMBER} head=${PR_HEAD_SHA} outcome=rerun base_run=${final_ci_delta_foreign_base_run} tests=${final_ci_delta_foreign_tests}"
			review_final_ci_failed_log delta_foreign_rerun_deferred "base_run=${final_ci_delta_foreign_base_run} tests=${final_ci_delta_foreign_tests}"
			return 0
		elif [[ "${final_ci_delta_own_verdict}" =~ ^handback=([1-9][0-9]*):([1-9][0-9]*)$ ]]; then
			# Issue #10925: the one re-run failed again on tests the base passes.
			final_ci_delta_foreign_tests="${BASH_REMATCH[1]}"
			final_ci_delta_foreign_base_run="${BASH_REMATCH[2]}"
			final_ci_delta_own_handback=true
			final_ci_delta_foreign_handback=true
			echo "REVIEW_FINAL_CI_DELTA_FOREIGN pr=${PR_NUMBER} head=${PR_HEAD_SHA} outcome=handback base_run=${final_ci_delta_foreign_base_run} tests=${final_ci_delta_foreign_tests}"
			review_final_ci_failed_log delta_foreign_handback "tests=${final_ci_delta_foreign_tests}"
		else
			local final_ci_delta_foreign_reason=""
			if [[ "${final_ci_delta_own_verdict}" =~ ^foreign_full=([a-z_]+)$ ]]; then
				final_ci_delta_foreign_reason="${BASH_REMATCH[1]}"
				final_ci_delta_own_verdict="reason=foreign_test"
			elif [[ "${final_ci_delta_own_verdict}" =~ ^rerun= ]]; then
				# A rerun answer on any attempt but 1: never a second re-run.
				final_ci_delta_foreign_reason="not_attempt_one"
				final_ci_delta_own_verdict="reason=foreign_test"
			elif [ "${final_ci_delta_own_verdict}" = "reason=foreign_test" ]; then
				final_ci_delta_foreign_reason="disabled"
			fi
			[[ "${final_ci_delta_own_verdict}" =~ ^reason=[a-z_]+$ ]] || final_ci_delta_own_verdict="reason=classifier_failed"
			echo "REVIEW_FINAL_CI_DELTA_OWN pr=${PR_NUMBER} head=${PR_HEAD_SHA} outcome=full_run ${final_ci_delta_own_verdict}"
			if [ -n "${final_ci_delta_foreign_reason}" ]; then
				echo "REVIEW_FINAL_CI_DELTA_FOREIGN pr=${PR_NUMBER} head=${PR_HEAD_SHA} outcome=full_run reason=${final_ci_delta_foreign_reason}"
			fi
		fi
	fi
	if [ "${FINAL_CI_FAILED_SYNC_QUICK:-false}" = "true" ] && [ "${final_ci_delta_own_handback}" != "true" ]; then
		review_final_ci_failed_dispatch_full_run "${final_ci_failed_head_ref}" "${final_ci_failed_head_repo}"
		return 0
	fi

	# Marker check: only a trusted author's marker for this exact head counts,
	# so an outside comment cannot suppress the hand-back.
	if ! comments_json="$(gh api --paginate "repos/${REPOSITORY}/issues/${PR_NUMBER}/comments?per_page=100" 2>/dev/null)"; then
		echo "::warning::Could not read the comments of PR #${PR_NUMBER}; not sending it back to review this run."
		review_final_ci_failed_log read_failed
		# Issue #10916: a delta-own hand-back that cannot go ahead keeps the full run.
		[ "${final_ci_delta_own_handback}" = "true" ] && review_final_ci_failed_dispatch_full_run "${final_ci_failed_head_ref}" "${final_ci_failed_head_repo}"
		return 0
	fi
	marker_seen="$(printf '%s' "${comments_json}" | jq -rs --arg marker "${REVIEW_FINAL_CI_FAILED_MARKER_PREFIX} pr=${PR_NUMBER} head=${PR_HEAD_SHA} -->" '
		[ .[] | (if type == "array" then .[] else empty end)
			| select(type == "object")
			| select(((.user.type // "") == "Bot") or ((.author_association // "") | IN("OWNER", "MEMBER", "COLLABORATOR")))
			| select((.body // "") | contains($marker)) ] | length > 0' 2>/dev/null | tail -n1)"
	if [ "${marker_seen}" = "true" ]; then
		review_final_ci_failed_log already_reported
		return 0
	fi
	if [ "${marker_seen}" != "false" ]; then
		echo "::warning::Could not parse the comments of PR #${PR_NUMBER}; not sending it back to review this run."
		review_final_ci_failed_log read_failed
		[ "${final_ci_delta_own_handback}" = "true" ] && review_final_ci_failed_dispatch_full_run "${final_ci_failed_head_ref}" "${final_ci_failed_head_repo}"
		return 0
	fi

	local final_ci_infra_reason=""
	# Issue #10916: skipped on a delta-own hand-back. Its verdict already needs
	# plain test failures only, the sweep never re-runs a `[delta]` run, and a
	# second 120 s classifier would not fit the job's 5-minute limit.
	if [ "${final_ci_delta_own_handback}" != "true" ]; then
		final_ci_infra_reason="$(review_final_ci_failed_infra_verdict "${final_ci_failed_base_ref}" "${final_ci_failed_head_ref}" "${final_ci_failed_head_repo}")"
	fi
	if [ "${final_ci_infra_reason}" = "stale_workflow_timeout" ] || [ "${final_ci_infra_reason}" = "stale_workflow_definition" ]; then
		# Issue #10093: the branch's old ci.yml cut a job off; the sweep's base
		# sync gives the head the base's workflow file instead of a review round.
		# Issue #11974: the same for a run the verify step stopped on that file.
		if review_final_ci_failed_post_stale_marker "${final_ci_failed_base_ref}" "${final_ci_infra_reason}"; then
			if [ "${final_ci_infra_reason}" = "stale_workflow_definition" ]; then
				echo "::notice::The final CI run for PR #${PR_NUMBER} stopped because the branch's older ci.yml differs from the copy the merged tree carries; the review sweep updates the branch from ${final_ci_failed_base_ref} instead of sending the PR back to review."
			else
				echo "::notice::The final CI run for PR #${PR_NUMBER} was cut off at a job time limit set by the branch's older ci.yml; the review sweep updates the branch from ${final_ci_failed_base_ref} instead of sending the PR back to review."
			fi
			review_final_ci_failed_log stale_workflow_sync_deferred "reason=${final_ci_infra_reason}"
			return 0
		fi
		echo "::warning::Could not post the stale-workflow marker on PR #${PR_NUMBER}; sending it back to review instead."
		final_ci_infra_reason=""
	fi
	if [ "${final_ci_infra_reason}" = "budget_timeout" ]; then
		# This notice is the deferral's durable record: the sweep matches its
		# exact text on this job (BUDGET_DEFERRAL_NOTICE in ci_cancelled_rerun.py).
		echo "::notice::The final CI run for PR #${PR_NUMBER} failed only because jobs covered by an open ai:ci-budget issue hit their time limit; the review sweep re-runs its failed jobs once instead of sending the PR back to review."
		review_final_ci_failed_log infra_rerun_deferred "reason=budget_timeout"
		return 0
	fi
	if [ -n "${final_ci_infra_reason}" ]; then
		echo "::notice::The final CI run for PR #${PR_NUMBER} failed for an infrastructure reason (${final_ci_infra_reason}); the review sweep re-runs its failed jobs once instead of sending the PR back to review."
		review_final_ci_failed_log infra_rerun_deferred "reason=${final_ci_infra_reason}"
		if [ "${final_ci_infra_reason}" = "abandoned" ]; then
			# Issue #10023 (G4): only cancelled jobs the sweep re-runs, no failed
			# test; the re-run's attempt 2 is handed back if it fails too.
			review_final_ci_failed_log deferred "reason=cancelled_jobs_rerun"
		fi
		return 0
	fi

	# Failure inherited from a red base (see the header): no review round.
	local final_ci_inherited_verdict="" final_ci_inherited_base_run final_ci_inherited_seen final_ci_inherited_overlap=""
	# Issue #10916 (D4): skipped on a delta-own hand-back (job time budget).
	if [ "${final_ci_delta_own_handback}" != "true" ]; then
		final_ci_inherited_verdict="$(review_final_ci_failed_inherited_verdict "${final_ci_failed_base_ref}" "${final_ci_failed_head_repo}")"
	fi
	# Issue #11340: a hand-back the classifier counted carries the overlap.
	case "${final_ci_inherited_verdict}" in
		"own inherited="*)
			final_ci_inherited_overlap="${final_ci_inherited_verdict#own inherited=}"
			[[ "${final_ci_inherited_overlap}" =~ ^[0-9]{1,4}$ ]] || final_ci_inherited_overlap=""
			final_ci_inherited_verdict=""
			;;
		base_run=*) ;;
		*) final_ci_inherited_verdict="" ;;
	esac
	if [ -n "${final_ci_inherited_verdict}" ]; then
		final_ci_inherited_base_run="${final_ci_inherited_verdict#base_run=}"
		final_ci_inherited_base_run="${final_ci_inherited_base_run%% *}"
		final_ci_inherited_seen="$(printf '%s' "${comments_json}" | jq -rs --arg marker "${REVIEW_FINAL_CI_INHERITED_MARKER_PREFIX} pr=${PR_NUMBER} head=${PR_HEAD_SHA} " '
			[ .[] | (if type == "array" then .[] else empty end)
				| select(type == "object")
				| select(((.user.type // "") == "Bot") or ((.author_association // "") | IN("OWNER", "MEMBER", "COLLABORATOR")))
				| select((.body // "") | contains($marker)) ] | length > 0' 2>/dev/null | tail -n1)"
		if [ "${final_ci_inherited_seen}" = "true" ] \
			|| review_final_ci_failed_post_inherited_marker "${final_ci_failed_base_ref}" "${final_ci_inherited_base_run}"; then
			echo "::notice::The final CI run for PR #${PR_NUMBER} failed only on tests already failing on ${final_ci_failed_base_ref}; it is not sent back to review, and the review sweep updates the branch once ${final_ci_failed_base_ref} is green."
			review_final_ci_failed_log inherited_deferred "reason=base_red ${final_ci_inherited_verdict}"
			return 0
		fi
		echo "::warning::Could not post the inherited-failure marker on PR #${PR_NUMBER}; sending it back to review instead."
	fi

	# The backticks are Markdown code spans, not command substitution.
	# shellcheck disable=SC2016
	body="$(printf '**The final CI run failed on head `%s`.** CI runs the full suite once, after review finished with this head. The PR goes back to review and autofix, which see the failing checks; the next head gets its own final run.\n\n%s pr=%s head=%s -->' \
		"${PR_HEAD_SHA:0:12}" "${REVIEW_FINAL_CI_FAILED_MARKER_PREFIX}" "${PR_NUMBER}" "${PR_HEAD_SHA}")"
	if [ "${final_ci_delta_foreign_handback}" = "true" ]; then
		# Issue #10925: the re-run of the failed jobs failed again.
		# shellcheck disable=SC2016
		body="$(printf '**The delta final CI run failed again on head `%s` after one re-run of its failed jobs, on tests that pass on the base branch.** No full run is started, because it would fail the same way. The PR goes back to review and autofix, which see the failing checks; the next head gets its own final run.\n\n%s pr=%s head=%s -->' \
			"${PR_HEAD_SHA:0:12}" "${REVIEW_FINAL_CI_FAILED_MARKER_PREFIX}" "${PR_NUMBER}" "${PR_HEAD_SHA}")"
	elif [ "${final_ci_delta_own_handback}" = "true" ]; then
		# shellcheck disable=SC2016
		body="$(printf '**The delta final CI run failed on head `%s`, only on tests this PR adds or changes.** No full run is started, because it would fail the same way. The PR goes back to review and autofix, which see the failing checks; the next head gets its own final run.\n\n%s pr=%s head=%s -->' \
			"${PR_HEAD_SHA:0:12}" "${REVIEW_FINAL_CI_FAILED_MARKER_PREFIX}" "${PR_NUMBER}" "${PR_HEAD_SHA}")"
	fi
	if [ -n "${final_ci_inherited_overlap}" ]; then
		# Issue #11340: one visible line before the marker; the marker stays the
		# last line, byte for byte, for its exact-match readers.
		local final_ci_inherited_line final_ci_failed_marker_line
		# shellcheck disable=SC2016
		final_ci_inherited_line="$(printf 'Tests in this run that are also failing on `%s`: inherited=%s.' "${final_ci_failed_base_ref}" "${final_ci_inherited_overlap}")"
		final_ci_failed_marker_line="${REVIEW_FINAL_CI_FAILED_MARKER_PREFIX} pr=${PR_NUMBER} head=${PR_HEAD_SHA} -->"
		body="${body%"${final_ci_failed_marker_line}"}${final_ci_inherited_line}

${final_ci_failed_marker_line}"
	fi
	local marker_attempt=1 marker_posted=false
	local retry_sleep="${FINAL_CI_FAILED_RETRY_SLEEP_SECS:-5}"
	{ [[ "${retry_sleep}" =~ ^[0-9]{1,2}$ ]] && [ "$((10#${retry_sleep}))" -le 60 ]; } || retry_sleep=5
	while [ "${marker_attempt}" -le 3 ]; do
		if gh api -X POST "repos/${REPOSITORY}/issues/${PR_NUMBER}/comments" -f body="${body}" >/dev/null 2>&1; then
			marker_posted=true
			break
		fi
		[ "${marker_attempt}" -lt 3 ] && sleep "${retry_sleep}"
		marker_attempt=$((marker_attempt + 1))
	done
	if [ "${marker_posted}" != "true" ]; then
		echo "::warning::Could not post the final CI failure marker on PR #${PR_NUMBER}; not sending it back to review."
		review_final_ci_failed_log marker_failed
		[ "${final_ci_delta_own_handback}" = "true" ] && review_final_ci_failed_dispatch_full_run "${final_ci_failed_head_ref}" "${final_ci_failed_head_repo}"
		return 0
	fi

	# Reuse the freshness hand-back's dispatch order (one implementation).
	# shellcheck source=/dev/null
	if ! source "${REVIEW_FINAL_CI_FAILED_SCRIPT_DIR}/review_freshness_ci_failed.sh" 2>/dev/null \
		|| ! type freshness_ci_failed_dispatch_review_workflow >/dev/null 2>&1; then
		echo "::warning::scripts/review_freshness_ci_failed.sh is unavailable; the next push or stall recovery re-runs review for PR #${PR_NUMBER}."
		review_final_ci_failed_log dispatch_failed "reason=helper_missing"
		return 0
	fi
	# Issue #12389: the marker is posted; an owned PR's review dispatch is the
	# merge queue controller's.
	if review_final_ci_failed_mc_owned final_ci_failed_review "${final_ci_failed_base_ref:-}" "${final_ci_failed_head_repo:--}"; then
		review_final_ci_failed_log merge_controller_owned "dispatch=review"
		return 0
	fi
	if candidate="$(REVIEW_AUTOFIX_CALLER_WORKFLOW_REF="" freshness_ci_failed_dispatch_review_workflow)"; then
		review_final_ci_failed_log redispatched "workflow=${candidate}"
		return 0
	fi
	echo "::warning::Could not dispatch a review workflow for PR #${PR_NUMBER}; the next push or stall recovery re-runs review."
	review_final_ci_failed_log dispatch_failed
	return 0
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
	review_final_ci_failed_main
fi
