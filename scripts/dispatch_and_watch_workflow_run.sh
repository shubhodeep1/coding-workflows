#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=./comprehensive_test_and_release_gh_api.sh
. "${SCRIPT_DIR}/comprehensive_test_and_release_gh_api.sh"
GITHUB_OUTPUT="${GITHUB_OUTPUT:-/dev/null}"
# The registration and completion polls read through
# gh_api_safe_quiet_print_read (issue #9888): the job token when the step
# exports GH_READ_TOKEN, the PAT otherwise. The dispatch, the one-off reads
# and the cancel stay on the PAT.
#
# DISPATCH_WATCH_FINAL_READ_ENABLED (default true; Refs #10541) is the off
# switch for three watcher fixes: one more status read of the watched run
# after the completion deadline (a run that completed just after it ends the
# step as the loop would), the runner-wait jobs read on the read helper above,
# and DISPATCH_WATCH_STOP_IGNORE_JOBS (default `workflow-log-analysis-test`;
# space-separated exact job names, set it empty to ignore none), whose failed
# gate jobs dispatch_watch_stop_release_gate leaves out of its failure count.
# Unset, empty or `true` (any case) keeps them on; `false` turns them off; any
# other value turns them off with a warning. Off runs the code as before.
#
# Runner-aware completion clock (issue #11042, follow-up to #10924):
# --max-runner-wait-secs <cap> (default 0 = off, today's behaviour) stops the
# completion watch counting the child's runner-queue time. While the watched
# run's status is `queued` or `requested` the deadline is
# dispatch + --completion-timeout-secs + cap. On the first poll that reads any
# other status (the child's first job got a runner; a `pending`/`waiting` hold
# is not a runner wait and starts the clock too), the time waited so far, at
# most the cap, is credited: deadline = dispatch + completion + credit, which
# is `now + completion` when the runner came within the cap. The fix stops
# counting queue time; it does not lengthen the run-time watch, and no watch
# ends earlier than it did before. A child that never gets a runner still ends
# at completion + cap as runner_wait (never_assigned), with the same
# DISPATCH_WATCH_RESULT / RELEASE_GATE_RUNNER_WAIT lines; a job that got its
# runner at or after the cap counts as late_assigned. Values above 10800
# are clamped with a warning. Uses the status read each poll already makes (no
# extra API call). One log line when the clock is on:
#   DISPATCH_WATCH_RUNNER_CLOCK outcome=started|cap_reached run=<id> waited_secs=<n> [credit_secs=<n>] cap_secs=<n>
# DISPATCH_WATCH_RUNNER_CLOCK_ENABLED (default true) is its off switch: unset,
# empty or `true` (any case) keeps it on; `false` turns it off; any other value
# turns it off with a warning that does not print the value.

usage()
{
	cat <<'EOF' >&2
Usage: dispatch_and_watch_workflow_run.sh \
	--repo <owner/repo> \
	--workflow <workflow.yml> \
	[--display-name <name>] \
	--registration-timeout-secs <secs> \
	[--registration-poll-interval-secs <secs>] \
	[--completion-timeout-secs <secs>] \
	[--completion-poll-interval-secs <secs>] \
	[--max-runner-wait-secs <secs>] \
	[--dispatch-max-attempts <n>] \
	[--dispatch-backoff-base-secs <n>] \
	[--allowed-conclusions <csv>] \
	[--status-log-prefix <prefix>] \
	[--snapshot-only] \
	[--dispatch-fail-open] \
	[--registration-fail-open] \
	[--field key=value]...

       dispatch_and_watch_workflow_run.sh --stop-release-gate \
	--repo <child owner/repo> \
	--watched-run-id <id> \
	[--display-name <name>] \
	[--runner-wait-reason <never_assigned|late_assigned|runner_wait_cap>]

       dispatch_and_watch_workflow_run.sh --alt-model-runner-wait
	(env: TEST_REPO, ALT_ISSUE_TITLE, ALT_CREATED_AFTER, ALT_WAIT_STARTED_AT)

       dispatch_and_watch_workflow_run.sh --cancel-issue-runs
	(env: TEST_REPO, CANCEL_ISSUE_TITLE, CANCEL_ISSUE_CREATED_AFTER)
EOF
}

require_numeric()
{
	local name="$1"
	local value="$2"
	if [[ ! "${value}" =~ ^[0-9]+$ ]]; then
		echo "::error::${name} must be an integer, got '${value}'" >&2
		exit 2
	fi
}

require_option_argument()
{
	local option="${1:-}"
	if [ "$#" -lt 2 ]; then
		echo "::error::${option} requires an argument" >&2
		usage
		exit 2
	fi
}

conclusion_allowed()
{
	local conclusion="$1"
	local allowed
	local allowed_value
	IFS=',' read -r -a allowed <<< "${ALLOWED_CONCLUSIONS_CSV}"
	for allowed_value in "${allowed[@]}"; do
		if [ "${conclusion}" = "${allowed_value}" ]; then
			return 0
		fi
	done
	return 1
}

# dispatch_watch_final_read_enabled (issue #10541)
# Resolves DISPATCH_WATCH_FINAL_READ_ENABLED once into
# DISPATCH_WATCH_FINAL_READ_STATE (on|off) and returns 0 when on, 1 when off.
# An unrecognised value warns once (the value is never printed) and counts as
# off. Call it in the parent shell before any use inside $( ), so the warning
# never lands in captured output and the cache is kept.
DISPATCH_WATCH_FINAL_READ_STATE=""

dispatch_watch_final_read_enabled()
{
	local final_read_switch=""
	if [ -z "${DISPATCH_WATCH_FINAL_READ_STATE}" ]; then
		final_read_switch="$(printf '%s' "${DISPATCH_WATCH_FINAL_READ_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
		case "${final_read_switch}" in
			true) DISPATCH_WATCH_FINAL_READ_STATE="on" ;;
			false) DISPATCH_WATCH_FINAL_READ_STATE="off" ;;
			*)
				echo "::warning::DISPATCH_WATCH_FINAL_READ_ENABLED is neither true nor false; treating it as false"
				DISPATCH_WATCH_FINAL_READ_STATE="off"
				;;
		esac
	fi
	[ "${DISPATCH_WATCH_FINAL_READ_STATE}" = "on" ]
}

# dispatch_watch_runner_clock_enabled (issue #11042)
# Resolves DISPATCH_WATCH_RUNNER_CLOCK_ENABLED once into
# DISPATCH_WATCH_RUNNER_CLOCK_STATE (on|off); returns 0 when on, 1 when off.
# An unrecognised value warns once (the value is never printed) and counts as
# off. Call it in the parent shell, never inside $( ).
DISPATCH_WATCH_RUNNER_CLOCK_STATE=""

dispatch_watch_runner_clock_enabled()
{
	local runner_clock_switch=""
	if [ -z "${DISPATCH_WATCH_RUNNER_CLOCK_STATE}" ]; then
		runner_clock_switch="$(printf '%s' "${DISPATCH_WATCH_RUNNER_CLOCK_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
		case "${runner_clock_switch}" in
			true) DISPATCH_WATCH_RUNNER_CLOCK_STATE="on" ;;
			false) DISPATCH_WATCH_RUNNER_CLOCK_STATE="off" ;;
			*)
				echo "::warning::DISPATCH_WATCH_RUNNER_CLOCK_ENABLED is neither true nor false; treating it as false"
				DISPATCH_WATCH_RUNNER_CLOCK_STATE="off"
				;;
		esac
	fi
	[ "${DISPATCH_WATCH_RUNNER_CLOCK_STATE}" = "on" ]
}

# dispatch_watch_read_watched_jobs <repo> <run_id> (issue #10541)
# Prints the watched run's jobs. With the fixes on (the cached state above),
# the read tries the job token first and falls back to the PAT; off, it reads
# on the PAT as before. Returns the read's status. Callers must resolve the
# state first with dispatch_watch_final_read_enabled in the parent shell (not
# inside $( ), where the cache would be lost); unresolved, it reads on the PAT.
dispatch_watch_read_watched_jobs()
{
	if [ "${DISPATCH_WATCH_FINAL_READ_STATE}" = "on" ]; then
		gh_api_safe_quiet_print_read "repos/$1/actions/runs/$2/jobs?per_page=100"
		return
	fi
	gh_api_safe_quiet_print "repos/$1/actions/runs/$2/jobs?per_page=100"
}

# Rate-limit wait for the dispatch (issue #10197).
#
# Release gate run 45927857867 lost its orphan-workflows-test job because
# `gh workflow run` hit the PAT's primary REST rate limit: five tries in 32 s
# failed and the limit reset 8 minutes later. A primary limit only clears at
# the reset GitHub reports, so a rate-limited dispatch now waits for it.
#
# The rate-limit text is matched with the same extended regex as
# _is_gh_rate_limit in scripts/gh_helpers.sh (kept in step by
# tests/test_dispatch_and_watch_rate_limit.py). This script and
# comprehensive_test_and_release_gh_api.sh stay self-contained and never
# source gh_helpers.sh, which is not always staged next to them; when
# _is_gh_rate_limit is already defined it is used instead.
DISPATCH_WATCH_RATE_LIMIT_RE='rate limit|abuse detection|secondary rate|HTTP 429'

dispatch_watch_is_rate_limit()
{
	if declare -F _is_gh_rate_limit >/dev/null 2>&1; then
		_is_gh_rate_limit "$1"
		return
	fi
	grep -qiE "${DISPATCH_WATCH_RATE_LIMIT_RE}" <<< "$1"
}

# dispatch_watch_rate_limit_plan <stderr text>
# Prints "<kind> <wait_s>":
#   - secondary limit text (`secondary rate`, `abuse detection`, the same test
#     _gh_rate_limit_wait_for uses): "secondary 60", no API call;
#   - otherwise one `GET /rate_limit` (GitHub does not count it) with the
#     step's GH_TOKEN, the token whose core bucket ran out (not gh_api_safe*,
#     which adds its own rate-limit backoff, and not the GH_READ_TOKEN read
#     path, which reads another token's bucket):
#       core.remaining == 0: "primary <max(reset - now, 0) + 5>";
#       core.remaining > 0:  "secondary 60" (the core bucket did not fail);
#       read failed or did not parse: "primary 60".
dispatch_watch_rate_limit_plan()
{
	local rl_text="${1:-}" rl_core="" rl_remaining="" rl_reset="" rl_now=0 rl_secs=0
	if grep -qiE 'secondary rate|abuse detection' <<< "${rl_text}"; then
		echo "secondary 60"
		return 0
	fi
	rl_core="$(timeout 20 gh api rate_limit --jq '.resources.core | "\(.remaining) \(.reset)"' 2>/dev/null || true)"
	read -r rl_remaining rl_reset _ <<< "${rl_core}" || true
	if [[ "${rl_remaining}" =~ ^[0-9]{1,9}$ ]] && [[ "${rl_reset}" =~ ^[0-9]{1,12}$ ]]; then
		if [ "$((10#${rl_remaining}))" -gt 0 ]; then
			echo "secondary 60"
			return 0
		fi
		rl_now="$(date +%s)"
		rl_secs=$(( 10#${rl_reset} - rl_now ))
		[ "${rl_secs}" -ge 0 ] || rl_secs=0
		echo "primary $(( rl_secs + 5 ))"
		return 0
	fi
	echo "primary 60"
}

# dispatch_watch_run_id_from_output <file>
# Prints the id from the last `https://<host>/<TARGET_REPO>/actions/runs/<id>`
# line in the file, or nothing when there is none. No API calls.
dispatch_watch_run_id_from_output()
{
	local out_line="" out_id=""
	while IFS= read -r out_line || [ -n "${out_line}" ]; do
		if [[ "${out_line}" =~ ^https://[A-Za-z0-9.-]+/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/actions/runs/([1-9][0-9]{0,18})[[:space:]]*$ ]] \
			&& [ "${BASH_REMATCH[1],,}" = "${TARGET_REPO,,}" ]; then
			out_id="${BASH_REMATCH[2]}"
		fi
	done < "${1}"
	printf '%s' "${out_id}"
}

# dispatch_workflow: runs `gh workflow run` with the --field values.
# - gh's stderr is captured and still printed to stderr; stdout is unchanged.
# - Newer gh versions print the URL of the run they created. When stdout holds
#   such a URL for TARGET_REPO, DISPATCH_RETURNED_RUN_ID is set to its run id
#   and the caller watches that run instead of looking one up; otherwise it
#   stays empty and the caller's list lookup applies.
# - Rate limit (issue #10197) and DISPATCH_RATE_LIMIT_MAX_WAIT_SECS > 0: wait
#   as dispatch_watch_rate_limit_plan says and try again. The wait does not
#   use up one of DISPATCH_MAX_ATTEMPTS. One line per wait:
#     DISPATCH_RATE_LIMIT_WAIT workflow=<file> kind=<primary|secondary> wait_s=<n> waited_total_s=<n> max_s=<n>
#   When the next wait would take the time spent past the cap, it logs
#     DISPATCH_RATE_LIMIT_WAIT ... max_s=<n> elapsed_s=<n> outcome=cap_reached
#   (waited_total_s = time waited so far), prints the existing `failed after
#   N attempts` error line and returns 1 without sleeping: a primary limit
#   cannot clear before its reset.
#   The time spent is the larger of the rate-limit waits and the wall-clock
#   time since DISPATCH_RATE_LIMIT_CLOCK_START_EPOCH, taken before the
#   pre-dispatch run-id lookup (elapsed_s). That lookup's gh_api_safe backoff
#   (up to 30+60+120 s on the same PAT) and the `GET /rate_limit` reads then
#   count against the cap, so a step's budget is pre-sleep + cap + watch
#   deadline + a margin for the post-wait backoff (<= 30 s) and gh calls.
#   After a wait, DISPATCH_RATE_LIMIT_RESUME_EPOCH records when dispatching
#   resumed, so the fallback registration window starts there.
# - Any other failure, or a cap of 0: the attempt count and backoff as before.
# API calls: one uncounted `GET /rate_limit` per rate-limited attempt that is
# not a secondary-limit message; none otherwise.
dispatch_workflow()
{
	local attempt=1
	local backoff=0
	local cmd=(gh workflow run "${WORKFLOW_FILE}" --repo "${TARGET_REPO}")
	local field
	local dispatch_err_file=""
	local dispatch_out_file=""
	local dispatch_err_text=""
	local rl_plan=""
	local rl_kind=""
	local rl_wait=0
	local rl_waited_total=0
	local rl_spent=0
	local rl_workflow_label=""
	for field in "${DISPATCH_FIELDS[@]}"; do
		cmd+=(--field "${field}")
	done
	rl_workflow_label="$(printf '%s' "${WORKFLOW_FILE}" | tr -cd 'A-Za-z0-9._-' | cut -c1-100)"
	# Without a temp file the stderr is not captured and every failure takes
	# the attempt/backoff path, as before.
	dispatch_err_file="$(mktemp 2>/dev/null || true)"
	dispatch_out_file="$(mktemp 2>/dev/null || true)"
	DISPATCH_RETURNED_RUN_ID=""

	while true; do
		dispatch_err_text=""
		if [ -n "${dispatch_err_file}" ]; then
			# Without a stdout temp file gh writes to stdout untouched (no
			# reopen of /dev/stdout, which would truncate a regular-file stdout).
			if { [ -n "${dispatch_out_file}" ] && "${cmd[@]}" >"${dispatch_out_file}" 2>"${dispatch_err_file}"; } \
				|| { [ -z "${dispatch_out_file}" ] && "${cmd[@]}" 2>"${dispatch_err_file}"; }; then
				cat "${dispatch_err_file}" >&2 2>/dev/null || true
				if [ -n "${dispatch_out_file}" ]; then
					cat "${dispatch_out_file}" 2>/dev/null || true
					DISPATCH_RETURNED_RUN_ID="$(dispatch_watch_run_id_from_output "${dispatch_out_file}")"
				fi
				rm -f "${dispatch_err_file}" ${dispatch_out_file:+"${dispatch_out_file}"}
				return 0
			fi
			[ -z "${dispatch_out_file}" ] || cat "${dispatch_out_file}" 2>/dev/null || true
			cat "${dispatch_err_file}" >&2 2>/dev/null || true
			dispatch_err_text="$(cat "${dispatch_err_file}" 2>/dev/null || true)"
		elif "${cmd[@]}"; then
			[ -z "${dispatch_out_file}" ] || rm -f "${dispatch_out_file}"
			return 0
		fi

		if [ "${DISPATCH_RATE_LIMIT_MAX_WAIT_SECS}" -gt 0 ] && [ -n "${dispatch_err_text}" ] \
			&& dispatch_watch_is_rate_limit "${dispatch_err_text}"; then
			rl_plan="$(dispatch_watch_rate_limit_plan "${dispatch_err_text}")"
			read -r rl_kind rl_wait _ <<< "${rl_plan}" || true
			if ! [[ "${rl_kind}" =~ ^(primary|secondary)$ ]] || ! [[ "${rl_wait}" =~ ^[0-9]{1,12}$ ]]; then
				rl_kind="primary"
				rl_wait=60
			fi
			rl_spent=0
			if [[ "${DISPATCH_RATE_LIMIT_CLOCK_START_EPOCH:-}" =~ ^[0-9]{1,12}$ ]]; then
				rl_spent=$(( $(date +%s) - 10#${DISPATCH_RATE_LIMIT_CLOCK_START_EPOCH} ))
				[ "${rl_spent}" -ge 0 ] || rl_spent=0
			fi
			[ "${rl_spent}" -ge "${rl_waited_total}" ] || rl_spent="${rl_waited_total}"
			if [ $(( rl_spent + rl_wait )) -gt "${DISPATCH_RATE_LIMIT_MAX_WAIT_SECS}" ]; then
				echo "DISPATCH_RATE_LIMIT_WAIT workflow=${rl_workflow_label} kind=${rl_kind} wait_s=${rl_wait} waited_total_s=${rl_waited_total} max_s=${DISPATCH_RATE_LIMIT_MAX_WAIT_SECS} elapsed_s=${rl_spent} outcome=cap_reached"
				echo "::error::gh workflow run ${WORKFLOW_FILE} failed after ${DISPATCH_MAX_ATTEMPTS} attempts"
				rm -f "${dispatch_err_file}" ${dispatch_out_file:+"${dispatch_out_file}"}
				return 1
			fi
			rl_waited_total=$(( rl_waited_total + rl_wait ))
			echo "DISPATCH_RATE_LIMIT_WAIT workflow=${rl_workflow_label} kind=${rl_kind} wait_s=${rl_wait} waited_total_s=${rl_waited_total} max_s=${DISPATCH_RATE_LIMIT_MAX_WAIT_SECS}"
			sleep "${rl_wait}"
			DISPATCH_RATE_LIMIT_RESUME_EPOCH="$(date +%s)"
			continue
		fi

		if [ "${attempt}" -ge "${DISPATCH_MAX_ATTEMPTS}" ]; then
			echo "::error::gh workflow run ${WORKFLOW_FILE} failed after ${DISPATCH_MAX_ATTEMPTS} attempts"
			[ -z "${dispatch_err_file}" ] || rm -f "${dispatch_err_file}"
			[ -z "${dispatch_out_file}" ] || rm -f "${dispatch_out_file}"
			return 1
		fi

		backoff=$(( DISPATCH_BACKOFF_BASE_SECS ** attempt ))
		echo "::warning::gh workflow run ${WORKFLOW_FILE} failed (attempt ${attempt}/${DISPATCH_MAX_ATTEMPTS}), retrying in ${backoff}s..."
		sleep "${backoff}"
		attempt=$((attempt + 1))
	done
}

# Release-gate runner wait (issue #10037, G3).
#
# dispatch_watch_stop_release_gate <watched_run_id> <display_name> <reason>
# Stops the release gate run this step belongs to (GITHUB_RUN_ID in
# GITHUB_REPOSITORY) after a watched child ended as runner_wait: the child
# never got a runner, or got one only in the last third of its budget. The
# gate cancels itself so the run ends `cancelled`, which both release scripts
# already read as "no attempt used". It never hides a real failure: when any
# gate job already ended failure or timed_out, or a still-running gate job
# already has a failed step (its always()/failure() steps still run), it does
# not cancel (outcome=real_failure_present). A job of the gate that fails in the few
# seconds between that read and the cancel landing may show as cancelled.
# Exception (issue #10541): with DISPATCH_WATCH_FINAL_READ_ENABLED on, failed
# gate jobs whose exact name is listed in DISPATCH_WATCH_STOP_IGNORE_JOBS
# (default `workflow-log-analysis-test`) are left out of that failure count,
# so the gate can still cancel; a plain line reports how many were left out.
# Runner-wait marker (issue #10910): a gate job that ended on its own runner
# wait fails through a step whose name starts with DISPATCH_WATCH_RUNNER_WAIT_STEP_PREFIX
# (`RUNNER_WAIT_ONLY:`). A job whose failed steps all carry that prefix (at
# least one; the job itself not timed_out) is left out of the failure count
# too, and a plain line reports how many. Any other failed step, or a failed
# job with no failed step, still counts as a real failure. Other gate jobs
# reuse the marker by naming their runner-wait fail step the same way.
# Issue #10924 reuses it in test-and-mark-stable.yml: the e2e-smoke-test
# job's "RUNNER_WAIT_ONLY: e2e <clarify|plan|implement|review> run got no
# runner" steps and the e2e-alt-model-test job's "RUNNER_WAIT_ONLY:
# alt-model run got no runner" step, each right after its wait step, which
# then passed after hitting its runner-wait cap (reason runner_wait_cap).
# Phase 6 (orchestrate-poll) is non-blocking: at its cap it ends with a
# warning and status=timeout and writes no runner_wait output, so its
# "RUNNER_WAIT_ONLY: e2e orchestrate run got no runner" step stays skipped
# and never fails the job.
# Log lines (stable prefix, matched by the heal intake):
#   RELEASE_GATE_RUNNER_WAIT outcome=cancel_requested|real_failure_present|stop_failed ...
# API calls: 1 gate-jobs read, 1 cancel. Returns 1 when the gate is not
# stopped (the caller then fails the step as before).
DISPATCH_WATCH_RUNNER_WAIT_STEP_PREFIX="RUNNER_WAIT_ONLY:"
dispatch_watch_stop_release_gate()
{
	local stop_watched="${1:-}" stop_display="${2:-}" stop_reason="${3:-}"
	local stop_jobs="" stop_real="" stop_waited=0 stop_wait_secs="${DISPATCH_WATCH_STOP_WAIT_SECS:-240}"
	local stop_ignore="" stop_ignored_failed="" stop_runner_wait_only=""
	# Issue #10910: a job that failed only through RUNNER_WAIT_ONLY: steps.
	local stop_rw_def='def rw_only: [.steps[]? | select(.conclusion == "failure" or .conclusion == "timed_out")] as $fs | (.conclusion != "timed_out") and ($fs | length) > 0 and all($fs[]; (.name // "") | tostring | startswith($rw_prefix));'
	# Issue #10541: failed gate jobs named in DISPATCH_WATCH_STOP_IGNORE_JOBS
	# (exact names; unset gives the default, empty ignores none) are left out
	# of the failure count. Off with DISPATCH_WATCH_FINAL_READ_ENABLED=false.
	if dispatch_watch_final_read_enabled; then
		stop_ignore="${DISPATCH_WATCH_STOP_IGNORE_JOBS-workflow-log-analysis-test}"
	fi
	stop_display="$(printf '%s' "${stop_display}" | tr '[:space:]' '_' | tr -cd 'A-Za-z0-9._:()/-' | cut -c1-60)"
	stop_reason="$(printf '%s' "${stop_reason}" | tr -cd 'a-z_' | cut -c1-40)"
	[[ "${stop_watched}" =~ ^[0-9]+$ ]] || stop_watched="none"
	[[ "${stop_wait_secs}" =~ ^[0-9]{1,5}$ ]] || stop_wait_secs=240
	if ! [[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]+$ ]] || ! [[ "${GITHUB_REPOSITORY:-}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
		echo "RELEASE_GATE_RUNNER_WAIT outcome=stop_failed detail=no_gate_run watched_run=${stop_watched} reason=${stop_reason:-unknown} display_name=${stop_display:-unknown}"
		return 1
	fi
	if ! stop_jobs="$(gh_api_safe_quiet_print "repos/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID}/jobs?per_page=100")" \
		|| ! stop_real="$(printf '%s' "${stop_jobs}" | jq -er --arg stop_ignore "${stop_ignore}" --arg rw_prefix "${DISPATCH_WATCH_RUNNER_WAIT_STEP_PREFIX}" "${stop_rw_def}"' ([$stop_ignore | splits("\\s+") | select(length > 0)]) as $ig | .jobs | if type == "array" then [.[] | select((((.name // "") | tostring) as $n | any($ig[]; . == $n)) | not) | select(.conclusion == "failure" or .conclusion == "timed_out" or any(.steps[]?; .conclusion == "failure" or .conclusion == "timed_out")) | select(rw_only | not)] | length else error("no jobs") end' 2>/dev/null)"; then
		echo "RELEASE_GATE_RUNNER_WAIT outcome=stop_failed detail=gate_jobs_unreadable gate_run=${GITHUB_RUN_ID} watched_run=${stop_watched} reason=${stop_reason:-unknown} display_name=${stop_display:-unknown}"
		return 1
	fi
	if [ -n "${stop_ignore}" ]; then
		# Network-free count of the failed jobs left out above; a plain line,
		# not a RELEASE_GATE_RUNNER_WAIT one.
		stop_ignored_failed="$(printf '%s' "${stop_jobs}" | jq -r --arg stop_ignore "${stop_ignore}" '([$stop_ignore | splits("\\s+") | select(length > 0)]) as $ig | [.jobs[] | select(((.name // "") | tostring) as $n | any($ig[]; . == $n)) | select(.conclusion == "failure" or .conclusion == "timed_out" or any(.steps[]?; .conclusion == "failure" or .conclusion == "timed_out"))] | length' 2>/dev/null || true)"
		if [[ "${stop_ignored_failed}" =~ ^[0-9]+$ ]] && [ "${stop_ignored_failed}" -gt 0 ]; then
			echo "Gate jobs left out of the failure count (DISPATCH_WATCH_STOP_IGNORE_JOBS): ignored_failed_jobs=${stop_ignored_failed}"
		fi
	fi
	# Network-free count of the runner-wait-only jobs left out above (issue
	# #10910); a plain line, not a RELEASE_GATE_RUNNER_WAIT one.
	stop_runner_wait_only="$(printf '%s' "${stop_jobs}" | jq -r --arg stop_ignore "${stop_ignore}" --arg rw_prefix "${DISPATCH_WATCH_RUNNER_WAIT_STEP_PREFIX}" "${stop_rw_def}"' ([$stop_ignore | splits("\\s+") | select(length > 0)]) as $ig | [.jobs[] | select((((.name // "") | tostring) as $n | any($ig[]; . == $n)) | not) | select(.conclusion == "failure" or any(.steps[]?; .conclusion == "failure" or .conclusion == "timed_out")) | select(rw_only)] | length' 2>/dev/null || true)"
	if [[ "${stop_runner_wait_only}" =~ ^[0-9]+$ ]] && [ "${stop_runner_wait_only}" -gt 0 ]; then
		echo "Gate jobs left out of the failure count (${DISPATCH_WATCH_RUNNER_WAIT_STEP_PREFIX} steps only): runner_wait_only_jobs=${stop_runner_wait_only}"
	fi
	if [ "${stop_real}" != "0" ]; then
		echo "RELEASE_GATE_RUNNER_WAIT outcome=real_failure_present gate_run=${GITHUB_RUN_ID} watched_run=${stop_watched} reason=${stop_reason:-unknown} failed_jobs=${stop_real} display_name=${stop_display:-unknown}"
		return 1
	fi
	echo "RELEASE_GATE_RUNNER_WAIT outcome=cancel_requested gate_run=${GITHUB_RUN_ID} watched_run=${stop_watched} reason=${stop_reason:-unknown} display_name=${stop_display:-unknown}"
	if ! timeout 20 gh api -X POST "repos/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID}/cancel" >/dev/null 2>&1; then
		echo "RELEASE_GATE_RUNNER_WAIT outcome=stop_failed detail=cancel_failed gate_run=${GITHUB_RUN_ID} watched_run=${stop_watched} reason=${stop_reason:-unknown} display_name=${stop_display:-unknown}"
		return 1
	fi
	# The runner kills this step once the cancel lands, so the job ends
	# cancelled, not failed.
	while [ "${stop_waited}" -lt "${stop_wait_secs}" ]; do
		sleep 10
		stop_waited=$((stop_waited + 10))
		# Progress line every 30 s; deliberately not a RELEASE_GATE_RUNNER_WAIT
		# line, which the heal intake matches at line start.
		[ $((stop_waited % 30)) -ne 0 ] || echo "Waiting for gate run #${GITHUB_RUN_ID} to be cancelled (waited_secs=${stop_waited})"
	done
	echo "RELEASE_GATE_RUNNER_WAIT outcome=stop_failed detail=still_running gate_run=${GITHUB_RUN_ID} watched_run=${stop_watched} reason=${stop_reason:-unknown} waited_secs=${stop_waited} display_name=${stop_display:-unknown}"
	return 1
}

# --alt-model-runner-wait (issue #10037, G3). Run by the "Wait for
# clarify→plan→implement (alt-model)" step of the e2e-alt-model-test job in
# .github/workflows/test-and-mark-stable.yml when its wait budget runs out
# (logic here keeps the workflow well under the 480,000-byte guard, §24).
#
# Decides whether the alt-model pipeline timed out only because this issue's
# runs waited for runners (release run 45296809251: the issue's runs sat 17 to
# 56 minutes in the runner queue). The step polls labels and has no single
# child run id, so the candidates are this issue's runs that are not
# completed: display_title equal to ALT_ISSUE_TITLE, created after
# ALT_CREATED_AFTER, status in_progress or queued.
#
# runner_wait only when ALL of these hold, otherwise timeout (fail closed):
#   - the in_progress listing is complete (at most 100 runs) and readable;
#   - a run of this issue that is pending or waiting (held by a concurrency
#     group or an environment), or a queued candidate with a waiting/pending
#     job, is held. A hold alone gives timeout reason=held. It does not block
#     runner_wait when another candidate qualifies below: the wait step
#     re-posts /approved every 600 s and the extra implement run queues in
#     the issue's ai-implement-<repo>-<issue> group behind the issue's own
#     run, so that hold is a side effect of the runner wait
#     (held_behind_runner_wait=<ids> on the result line);
#   - at least one candidate exists and at most ALT_RUNNER_WAIT_MAX_RUNS
#     candidates (queued and in_progress together) are found;
#   - at least one candidate was created at or before the two-thirds point of
#     the budget, so it waited at least a third of the budget;
#   - every job of every in_progress candidate is status=queued with no
#     runner_name, or started its first step in the last third of the budget
#     and has no failed conclusion or step. An in_progress candidate whose
#     jobs cannot be read, or that has no jobs, gives timeout.
# A queued candidate has no job with a runner; its jobs are read only to rule
# out a held job (an unreadable list gives timeout). A held queued candidate
# never counts as the early candidate. A truncated queued
# listing only leaves out more queued runs, which cannot turn a timeout into
# runner_wait.
#
# On runner_wait it writes runner_wait=true to GITHUB_OUTPUT. With
# DISPATCH_WATCH_STOP_RELEASE_GATE=true it cancels the candidates and the
# held runs, and stops
# the gate (dispatch_watch_stop_release_gate), which prints the
# RELEASE_GATE_RUNNER_WAIT lines the heal intake matches.
#
# Predecessor queue (issue #10975): when candidates exist but none was created
# early enough on its own (the result would be held or queued_late), the
# queue time of this issue's completed clarify/plan runs created at or before
# the earliest candidate (created_at to the earlier of first step start and
# that candidate's creation, see alt_rw_predecessor_queue) is added: a candidate counts as
# early when created at or before the two-thirds point plus that queue time.
# The in_progress ran_early and failed-job rules keep the unshifted point.
# Off with ALT_RUNNER_WAIT_PREDECESSOR_QUEUE_ENABLED=false.
#
# Env: TEST_REPO, ALT_ISSUE_TITLE, ALT_CREATED_AFTER, ALT_WAIT_STARTED_AT
# (epoch the wait began), ALT_WAIT_BUDGET_SECS (default 4500),
# ALT_RUNNER_WAIT_MAX_RUNS (default 5), DISPATCH_WATCH_STOP_RELEASE_GATE
# (default false), ALT_RUNNER_WAIT_PREDECESSOR_QUEUE_ENABLED (default true;
# any value other than true/false warns once and counts as false).
# API calls: 4 listings (in_progress, queued, pending, waiting), 1 jobs read
# per queued or in_progress candidate (at most ALT_RUNNER_WAIT_MAX_RUNS), plus
# the cancels on a stop. Only when the predecessor queue is consulted: 1
# completed listing plus 1 jobs read per completed clarify/plan run (at most
# ALT_RUNNER_WAIT_MAX_RUNS).
# Log lines (stable prefixes):
#   ALT_MODEL_RUNNER_WAIT_PREDECESSORS outcome=credited|none|unreadable|disabled queue_secs=<n> runs=<ids|->
#   ALT_MODEL_RUNNER_WAIT outcome=runner_wait|timeout reason=<r> runs=<ids|-> [held_behind_runner_wait=<ids>]
# Always returns 0: the caller fails the step as before.
ALT_RW_BUDGET="${ALT_WAIT_BUDGET_SECS:-4500}"
ALT_RW_MAX_RUNS="${ALT_RUNNER_WAIT_MAX_RUNS:-5}"

alt_rw_result()
{
	echo "ALT_MODEL_RUNNER_WAIT outcome=$1 reason=$2 runs=${3:--}${4:+ held_behind_runner_wait=$4}"
}

# Prints the runs listing for one status, or fails.
alt_rw_list()
{
	timeout 30 gh api -X GET "repos/${TEST_REPO}/actions/runs" -f "status=$1" -f "created=>${ALT_CREATED_AFTER}" -f per_page=100 2>/dev/null
}

# alt_rw_predecessor_queue_enabled (issue #10975)
# Resolves ALT_RUNNER_WAIT_PREDECESSOR_QUEUE_ENABLED (default true) once into
# ALT_RW_PRED_STATE (on|off); returns 0 when on. An unrecognised value warns
# once (the value is never printed) and counts as off. Call it in the parent
# shell, never inside $( ).
ALT_RW_PRED_STATE=""

alt_rw_predecessor_queue_enabled()
{
	local alt_rw_pred_switch=""
	if [ -z "${ALT_RW_PRED_STATE}" ]; then
		alt_rw_pred_switch="$(printf '%s' "${ALT_RUNNER_WAIT_PREDECESSOR_QUEUE_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
		case "${alt_rw_pred_switch}" in
			true) ALT_RW_PRED_STATE="on" ;;
			false) ALT_RW_PRED_STATE="off" ;;
			*)
				echo "::warning::ALT_RUNNER_WAIT_PREDECESSOR_QUEUE_ENABLED is neither true nor false; treating it as false"
				ALT_RW_PRED_STATE="off"
				;;
		esac
	fi
	[ "${ALT_RW_PRED_STATE}" = "on" ]
}

# alt_rw_predecessor_queue (issue #10975)
# Sums the runner-queue time of this issue's completed clarify/plan runs:
# for each, its first step start minus its created_at, clamped to
# [0, ALT_RW_BUDGET]; the total is clamped to ALT_RW_BUDGET too. Reads one
# completed listing (same created/per_page scope as alt_rw_list) and one jobs
# list per kept run (at most ALT_RW_MAX_RUNS, oldest first). A run whose
# jobs cannot be read, or that has no started step, adds 0 (fail closed).
# Each interval ends no later than the earliest candidate's creation, and
# queue intervals that overlap an earlier counted one add only the part after
# it, so the same wall-clock queue time is never counted twice. A listing
# whose total_count is unreadable or above the 100-run page may have dropped
# the issue's oldest runs: the visible runs still give a lower-bound credit,
# and a truncated listing that yields no credit reports `unreadable`, not
# `none`.
# Sets ALT_RW_PRED_SECS, ALT_RW_PRED_RUNS (credited ids, comma-separated) and
# ALT_RW_PRED_OUTCOME (credited|none|unreadable|disabled).
ALT_RW_PRED_SECS=0
ALT_RW_PRED_RUNS=""
ALT_RW_PRED_OUTCOME="none"

alt_rw_predecessor_queue()
{
	local alt_rw_pred_json="" alt_rw_pred_rows="" alt_rw_pred_id="" alt_rw_pred_created=""
	local alt_rw_pred_jobs="" alt_rw_pred_start="" alt_rw_pred_wait=0
	local alt_rw_pred_total="" alt_rw_pred_truncated=0 alt_rw_pred_last_end=0 alt_rw_pred_from=0
	local alt_rw_pred_before=0
	ALT_RW_PRED_SECS=0
	ALT_RW_PRED_RUNS=""
	ALT_RW_PRED_OUTCOME="none"
	if ! alt_rw_predecessor_queue_enabled; then
		ALT_RW_PRED_OUTCOME="disabled"
		return 0
	fi
	# Only runs created at or before the earliest candidate, and each credited
	# interval ends no later than that candidate's creation: queue time after
	# it lies inside the candidate's own wait (no double count). An unparsed
	# candidate time keeps no run (fail closed).
	[[ "${alt_rw_min_created:-}" =~ ^[1-9][0-9]*$ ]] && alt_rw_pred_before="${alt_rw_min_created}"
	if ! alt_rw_pred_json="$(alt_rw_list completed)" \
		|| ! alt_rw_pred_rows="$(printf '%s' "${alt_rw_pred_json}" | jq -er --arg title "${ALT_ISSUE_TITLE}" --argjson max "${ALT_RW_MAX_RUNS}" --argjson before "${alt_rw_pred_before}" '
			if (.workflow_runs | type) != "array" then error("no runs") else
			[.workflow_runs[] | select(type == "object")
				| select(((.display_title // "") | tostring) == $title)
				| select(((.name // "") | tostring) | test("clarify|plan"; "i"))
				| select(((.conclusion // "") | tostring) != "skipped")
				| select((.id | type) == "number" and .id > 0 and .id == (.id | floor))
				| {id: .id, created: ((.created_at // "") | tostring | sub("\\.[0-9]+Z$"; "Z") | (try fromdateiso8601 catch 0))}
				| select(.created > 0 and .created <= $before)]
			| sort_by(.created) | .[:$max] | map("\(.id) \(.created)") | join("\n") end' 2>/dev/null)"; then
		ALT_RW_PRED_OUTCOME="unreadable"
		return 0
	fi
	alt_rw_pred_total="$(printf '%s' "${alt_rw_pred_json}" | jq -er '.total_count | numbers' 2>/dev/null || true)"
	if ! [[ "${alt_rw_pred_total:-}" =~ ^[0-9]+$ ]] || [ "${alt_rw_pred_total}" -gt 100 ]; then
		alt_rw_pred_truncated=1
	fi
	while read -r alt_rw_pred_id alt_rw_pred_created; do
		[[ "${alt_rw_pred_id:-}" =~ ^[0-9]+$ ]] || continue
		[[ "${alt_rw_pred_created:-}" =~ ^[1-9][0-9]*$ ]] || continue
		alt_rw_pred_jobs="$(timeout 30 gh api "repos/${TEST_REPO}/actions/runs/${alt_rw_pred_id}/jobs?per_page=100" 2>/dev/null || true)"
		alt_rw_pred_start="$(printf '%s' "${alt_rw_pred_jobs}" | jq -r '
			if (.jobs | type) != "array" then "" else
			([.jobs[] | select(type == "object") | .steps[]? | (.started_at // empty) | tostring | sub("\\.[0-9]+Z$"; "Z") | (try fromdateiso8601 catch empty)] | min) // "" end' 2>/dev/null || true)"
		[[ "${alt_rw_pred_start:-}" =~ ^[1-9][0-9]*$ ]] || continue
		# Cap the interval at the earliest candidate's creation: queue time
		# after it lies inside the candidate's own wait (no double count).
		[ "${alt_rw_pred_start}" -le "${alt_rw_pred_before}" ] || alt_rw_pred_start="${alt_rw_pred_before}"
		alt_rw_pred_from="${alt_rw_pred_created}"
		[ "${alt_rw_pred_last_end}" -le "${alt_rw_pred_from}" ] || alt_rw_pred_from="${alt_rw_pred_last_end}"
		[ "${alt_rw_pred_last_end}" -ge "${alt_rw_pred_start}" ] || alt_rw_pred_last_end="${alt_rw_pred_start}"
		alt_rw_pred_wait=$(( alt_rw_pred_start - alt_rw_pred_from ))
		[ "${alt_rw_pred_wait}" -gt 0 ] || continue
		[ "${alt_rw_pred_wait}" -le "${ALT_RW_BUDGET}" ] || alt_rw_pred_wait="${ALT_RW_BUDGET}"
		ALT_RW_PRED_SECS=$(( ALT_RW_PRED_SECS + alt_rw_pred_wait ))
		ALT_RW_PRED_RUNS="${ALT_RW_PRED_RUNS:+${ALT_RW_PRED_RUNS},}${alt_rw_pred_id}"
	done <<< "${alt_rw_pred_rows}"
	[ "${ALT_RW_PRED_SECS}" -le "${ALT_RW_BUDGET}" ] || ALT_RW_PRED_SECS="${ALT_RW_BUDGET}"
	[ "${ALT_RW_PRED_SECS}" -eq 0 ] || ALT_RW_PRED_OUTCOME="credited"
	if [ "${ALT_RW_PRED_OUTCOME}" = "none" ] && [ "${alt_rw_pred_truncated}" = "1" ]; then
		ALT_RW_PRED_OUTCOME="unreadable"
	fi
	return 0
}

dispatch_watch_alt_model_runner_wait()
{
	[[ "${ALT_RW_BUDGET}" =~ ^[1-9][0-9]{0,5}$ ]] || ALT_RW_BUDGET=4500
	[[ "${ALT_RW_MAX_RUNS}" =~ ^[1-9][0-9]?$ ]] || ALT_RW_MAX_RUNS=5
	if ! [[ "${TEST_REPO:-}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || [ -z "${ALT_ISSUE_TITLE:-}" ] \
		|| ! [[ "${ALT_CREATED_AFTER:-}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] \
		|| ! [[ "${ALT_WAIT_STARTED_AT:-}" =~ ^[0-9]+$ ]]; then
		alt_rw_result timeout missing_input
		return 0
	fi
	ALT_RW_TWO_THIRDS=$(( ALT_WAIT_STARTED_AT + ALT_RW_BUDGET * 2 / 3 ))

	# Candidate rows "<id> <created_epoch>" of one listing; fails on a bad page.
	alt_rw_candidates()
	{
		printf '%s' "$1" | jq -er --arg title "${ALT_ISSUE_TITLE}" '
			if (.workflow_runs | type) != "array" then error("no runs") else
			[.workflow_runs[] | select(type == "object")
				| select(((.display_title // "") | tostring) == $title)
				| select(((.status // "") | tostring) != "completed")
				| "\(.id) \((.created_at // "") | tostring | sub("\\.[0-9]+Z$"; "Z") | (try fromdateiso8601 catch 0))"]
			| join("\n") end' 2>/dev/null
	}

	if ! alt_rw_in_progress_json="$(alt_rw_list in_progress)" \
		|| ! alt_rw_in_progress_total="$(printf '%s' "${alt_rw_in_progress_json}" | jq -er '.total_count | numbers' 2>/dev/null)" \
		|| ! alt_rw_in_progress="$(alt_rw_candidates "${alt_rw_in_progress_json}")"; then
		alt_rw_result timeout listing_unreadable
		return 0
	fi
	if [ "${alt_rw_in_progress_total}" -gt 100 ]; then
		alt_rw_result timeout listing_truncated
		return 0
	fi
	if ! alt_rw_queued_json="$(alt_rw_list queued)" || ! alt_rw_queued="$(alt_rw_candidates "${alt_rw_queued_json}")"; then
		alt_rw_result timeout listing_unreadable
		return 0
	fi
	# Runs of this issue held in `pending`/`waiting` (a concurrency group or
	# an environment). Kept, not returned at once: the result is held only
	# when no candidate below qualifies as a runner wait (see the header).
	alt_rw_held_ids=""
	for alt_rw_held_status in pending waiting; do
		if ! alt_rw_held_json="$(alt_rw_list "${alt_rw_held_status}")" || ! alt_rw_held="$(alt_rw_candidates "${alt_rw_held_json}")"; then
			alt_rw_result timeout listing_unreadable
			return 0
		fi
		alt_rw_held_part="$(printf '%s\n' "${alt_rw_held}" | awk '$1 ~ /^[0-9]+$/ {print $1}' | paste -sd, -)"
		[ -z "${alt_rw_held_part}" ] || alt_rw_held_ids="${alt_rw_held_ids:+${alt_rw_held_ids},}${alt_rw_held_part}"
	done

	alt_rw_ids=""
	alt_rw_early=0
	alt_rw_min_created=""
	alt_rw_in_progress_count=0
	alt_rw_read_count=0
	while read -r alt_rw_id alt_rw_created; do
		[[ "${alt_rw_id:-}" =~ ^[0-9]+$ ]] || continue
		alt_rw_read_count=$((alt_rw_read_count + 1))
		# The id joins alt_rw_ids only after the held check below, so a held
		# queued run is listed (and cancelled) once, with the held runs, and
		# is never passed to the gate stop as the watched run.
		if [ "${alt_rw_read_count}" -gt "${ALT_RW_MAX_RUNS}" ]; then
			alt_rw_result timeout too_many_runs "${alt_rw_ids:+${alt_rw_ids},}${alt_rw_id}"
			return 0
		fi
		# A queued run has no job with a runner, but one of its jobs can be
		# held in waiting/pending (job-level concurrency or an environment):
		# that is not a runner wait. An unreadable jobs list fails closed.
		alt_rw_jobs="$(timeout 30 gh api "repos/${TEST_REPO}/actions/runs/${alt_rw_id}/jobs?per_page=100" 2>/dev/null || true)"
		alt_rw_verdict="$(printf '%s' "${alt_rw_jobs}" | jq -r '
			if (.jobs | type) != "array" then "unreadable"
			elif any(.jobs[] | select(type == "object"); ((.status // "") | tostring | IN("waiting", "pending")) and (((.runner_name // "") | tostring) == "")) then "held"
			else "wait" end' 2>/dev/null || echo unreadable)"
		if [ "${alt_rw_verdict}" = "held" ]; then
			# Kept with the held runs; it never counts as the early candidate.
			alt_rw_held_ids="${alt_rw_held_ids:+${alt_rw_held_ids},}${alt_rw_id}"
			continue
		fi
		if [ "${alt_rw_verdict}" != "wait" ]; then
			alt_rw_result timeout jobs_unreadable "${alt_rw_ids:+${alt_rw_ids},}${alt_rw_id}"
			return 0
		fi
		alt_rw_ids="${alt_rw_ids:+${alt_rw_ids},}${alt_rw_id}"
		if [[ "${alt_rw_created:-}" =~ ^[1-9][0-9]*$ ]]; then
			{ [ -n "${alt_rw_min_created}" ] && [ "${alt_rw_min_created}" -le "${alt_rw_created}" ]; } || alt_rw_min_created="${alt_rw_created}"
		fi
		if [[ "${alt_rw_created:-}" =~ ^[1-9][0-9]*$ ]] && [ "${alt_rw_created}" -le "${ALT_RW_TWO_THIRDS}" ]; then
			alt_rw_early=1
		fi
	done <<< "${alt_rw_queued}"
	while read -r alt_rw_id alt_rw_created; do
		[[ "${alt_rw_id:-}" =~ ^[0-9]+$ ]] || continue
		alt_rw_in_progress_count=$((alt_rw_in_progress_count + 1))
		alt_rw_read_count=$((alt_rw_read_count + 1))
		alt_rw_ids="${alt_rw_ids:+${alt_rw_ids},}${alt_rw_id}"
		if [ "${alt_rw_read_count}" -gt "${ALT_RW_MAX_RUNS}" ]; then
			alt_rw_result timeout too_many_runs "${alt_rw_ids}"
			return 0
		fi
		if [[ "${alt_rw_created:-}" =~ ^[1-9][0-9]*$ ]]; then
			{ [ -n "${alt_rw_min_created}" ] && [ "${alt_rw_min_created}" -le "${alt_rw_created}" ]; } || alt_rw_min_created="${alt_rw_created}"
		fi
		if [[ "${alt_rw_created:-}" =~ ^[1-9][0-9]*$ ]] && [ "${alt_rw_created}" -le "${ALT_RW_TWO_THIRDS}" ]; then
			alt_rw_early=1
		fi
		alt_rw_jobs="$(timeout 30 gh api "repos/${TEST_REPO}/actions/runs/${alt_rw_id}/jobs?per_page=100" 2>/dev/null || true)"
		alt_rw_verdict="$(printf '%s' "${alt_rw_jobs}" | jq -r --argjson two_thirds "${ALT_RW_TWO_THIRDS}" '
			if (.jobs | type) != "array" or (.jobs | length) == 0 then "unreadable" else
			[.jobs[] | select(type == "object") | {
				queued_no_runner: (((.status // "") | tostring) == "queued" and (((.runner_name // "") | tostring) == "")),
				failed: ((((.conclusion // "") | tostring) | IN("failure", "timed_out")) or any(.steps[]?; ((.conclusion // "") | tostring) | IN("failure", "timed_out"))),
				start: ([.steps[]? | (.started_at // empty) | tostring | sub("\\.[0-9]+Z$"; "Z") | (try fromdateiso8601 catch empty)] | min)
			}]
			| if all(.[]; .queued_no_runner or (.start != null and .start >= $two_thirds and (.failed | not))) then "wait" else "ran_early" end
			end' 2>/dev/null || echo unreadable)"
		if [ "${alt_rw_verdict}" != "wait" ]; then
			case "${alt_rw_verdict}" in ran_early) ;; *) alt_rw_verdict="jobs_unreadable" ;; esac
			alt_rw_result timeout "${alt_rw_verdict}" "${alt_rw_ids}"
			return 0
		fi
	done <<< "${alt_rw_in_progress}"

	# Predecessor queue credit (issue #10975): with a candidate but none
	# early on its own (today's held or queued_late), count the queue time
	# of this issue's completed clarify/plan runs. The candidate's own wait
	# plus that queue time must still reach a third of the budget. The
	# in_progress ran_early and failed-job rules above keep the unshifted
	# two-thirds point. The common path makes no extra API call.
	if [ -n "${alt_rw_ids}" ] && [ "${alt_rw_early}" != "1" ]; then
		alt_rw_predecessor_queue
		echo "ALT_MODEL_RUNNER_WAIT_PREDECESSORS outcome=${ALT_RW_PRED_OUTCOME} queue_secs=${ALT_RW_PRED_SECS} runs=${ALT_RW_PRED_RUNS:--}"
		if [ "${ALT_RW_PRED_OUTCOME}" = "credited" ] && [ "${ALT_RW_PRED_SECS}" -gt 0 ] \
			&& [[ "${alt_rw_min_created}" =~ ^[1-9][0-9]*$ ]] \
			&& [ "${alt_rw_min_created}" -le $(( ALT_RW_TWO_THIRDS + ALT_RW_PRED_SECS )) ]; then
			alt_rw_early=1
		fi
	fi

	# A hold with no candidate that waited early for a runner stays a
	# timeout (fail closed).
	if [ -n "${alt_rw_held_ids}" ] && { [ -z "${alt_rw_ids}" ] || [ "${alt_rw_early}" != "1" ]; }; then
		alt_rw_result timeout held "${alt_rw_held_ids}"
		return 0
	fi
	if [ -z "${alt_rw_ids}" ]; then
		alt_rw_result timeout no_runs_in_flight
		return 0
	fi
	if [ "${alt_rw_early}" != "1" ]; then
		alt_rw_result timeout queued_late "${alt_rw_ids}"
		return 0
	fi

	# never_assigned when no candidate got a runner, late_assigned otherwise.
	alt_rw_reason="never_assigned"
	[ "${alt_rw_in_progress_count}" -eq 0 ] || alt_rw_reason="late_assigned"
	alt_rw_result runner_wait "${alt_rw_reason}" "${alt_rw_ids}" "${alt_rw_held_ids}"
	echo "runner_wait=true" >> "${GITHUB_OUTPUT}"
	if [ "$(printf '%s' "${DISPATCH_WATCH_STOP_RELEASE_GATE:-false}" | tr '[:upper:]' '[:lower:]')" = "true" ]; then
		IFS=',' read -r -a alt_rw_all <<< "${alt_rw_ids}${alt_rw_held_ids:+,${alt_rw_held_ids}}"
		for alt_rw_id in "${alt_rw_all[@]}"; do
			timeout 20 gh api -X POST "repos/${TEST_REPO}/actions/runs/${alt_rw_id}/cancel" >/dev/null 2>&1 \
				|| echo "::warning::Could not cancel alt-model run #${alt_rw_id} after the runner wait"
		done
		dispatch_watch_stop_release_gate "${alt_rw_ids%%,*}" alt-model "${alt_rw_reason}" || true
	fi
	return 0
}

# --cancel-issue-runs (issue #10037, G3). Run by the e2e-smoke-test and
# e2e-alt-model-test jobs' step "Cancel the test issue's runs when the gate is
# cancelled" (if: cancelled()) in .github/workflows/test-and-mark-stable.yml.
# Cancels every run of TEST_REPO created after CANCEL_ISSUE_CREATED_AFTER whose
# display_title equals CANCEL_ISSUE_TITLE and whose status is queued,
# in_progress, pending or waiting, so the test issue's issue-triggered pipeline
# runs (clarify, plan, implement) do not keep holding or queueing runners after
# the gate ends. Review runs carry the PR title, not the issue title, so they
# never match here; cancel_on_pr_close cancels them once the job's always()
# cleanup closes the PR. Same title + created-after scope as the alt-model
# check above. Each listing reads one page of 100 runs; a listing with more
# matches warns that some runs may stay queued.
# Best effort: a missing input skips it, a failed listing or cancel only warns.
# API calls: 4 listings, plus 1 cancel per matching run. Always returns 0.
dispatch_watch_cancel_issue_runs()
{
	local ci_status="" ci_json="" ci_ids="" ci_id="" ci_total=""
	if ! [[ "${TEST_REPO:-}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || [ -z "${CANCEL_ISSUE_TITLE:-}" ] \
		|| ! [[ "${CANCEL_ISSUE_CREATED_AFTER:-}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]]; then
		echo "Cancel of the test issue's runs skipped: no issue title or creation time"
		return 0
	fi
	for ci_status in queued in_progress pending waiting; do
		if ! ci_json="$(timeout 30 gh api -X GET "repos/${TEST_REPO}/actions/runs" -f "status=${ci_status}" -f "created=>${CANCEL_ISSUE_CREATED_AFTER}" -f per_page=100 2>/dev/null)" \
			|| ! ci_ids="$(printf '%s' "${ci_json}" | jq -er --arg title "${CANCEL_ISSUE_TITLE}" 'if (.workflow_runs | type) != "array" then error("no runs") else [.workflow_runs[] | select(type == "object") | select(((.display_title // "") | tostring) == $title) | select(((.status // "") | tostring) != "completed") | (.id | tostring)] | join(" ") end' 2>/dev/null)"; then
			echo "::warning::Could not list the test issue's ${ci_status} runs after the gate was cancelled"
			continue
		fi
		ci_total="$(printf '%s' "${ci_json}" | jq -r '.total_count // 0 | numbers' 2>/dev/null || echo 0)"
		if [[ "${ci_total}" =~ ^[0-9]+$ ]] && [ "${ci_total}" -gt 100 ]; then
			echo "::warning::The ${ci_status} run listing was cut off at 100 of ${ci_total} runs; some runs of the test issue may stay queued"
		fi
		for ci_id in ${ci_ids}; do
			[[ "${ci_id}" =~ ^[0-9]+$ ]] || continue
			if timeout 20 gh api -X POST "repos/${TEST_REPO}/actions/runs/${ci_id}/cancel" >/dev/null 2>&1; then
				echo "Cancel requested for run #${ci_id} of the test issue (gate cancelled)"
			else
				echo "::warning::Could not cancel run #${ci_id} of the test issue after the gate was cancelled"
			fi
		done
	done
	return 0
}

TARGET_REPO=""
WORKFLOW_FILE=""
DISPLAY_NAME=""
REGISTRATION_TIMEOUT_SECS=""
REGISTRATION_POLL_INTERVAL_SECS=5
COMPLETION_TIMEOUT_SECS=""
COMPLETION_POLL_INTERVAL_SECS=15
MAX_RUNNER_WAIT_SECS=0
DISPATCH_MAX_ATTEMPTS=1
DISPATCH_BACKOFF_BASE_SECS=2
ALLOWED_CONCLUSIONS_CSV="success"
STATUS_LOG_PREFIX=""
SNAPSHOT_ONLY=0
DISPATCH_FAIL_OPEN=0
REGISTRATION_FAIL_OPEN=0
DISPATCH_FIELDS=()
STOP_RELEASE_GATE_MODE=0
ALT_MODEL_RUNNER_WAIT_MODE=0
CANCEL_ISSUE_RUNS_MODE=0
WATCHED_RUN_ID=""
RUNNER_WAIT_REASON=""

while [ "$#" -gt 0 ]; do
	case "$1" in
		--repo)
			require_option_argument "$@"
			TARGET_REPO="$2"
			shift 2
			;;
		--workflow)
			require_option_argument "$@"
			WORKFLOW_FILE="$2"
			shift 2
			;;
		--display-name)
			require_option_argument "$@"
			DISPLAY_NAME="$2"
			shift 2
			;;
		--registration-timeout-secs)
			require_option_argument "$@"
			REGISTRATION_TIMEOUT_SECS="$2"
			shift 2
			;;
		--registration-poll-interval-secs)
			require_option_argument "$@"
			REGISTRATION_POLL_INTERVAL_SECS="$2"
			shift 2
			;;
		--completion-timeout-secs)
			require_option_argument "$@"
			COMPLETION_TIMEOUT_SECS="$2"
			shift 2
			;;
		--completion-poll-interval-secs)
			require_option_argument "$@"
			COMPLETION_POLL_INTERVAL_SECS="$2"
			shift 2
			;;
		--max-runner-wait-secs)
			require_option_argument "$@"
			MAX_RUNNER_WAIT_SECS="$2"
			shift 2
			;;
		--dispatch-max-attempts)
			require_option_argument "$@"
			DISPATCH_MAX_ATTEMPTS="$2"
			shift 2
			;;
		--dispatch-backoff-base-secs)
			require_option_argument "$@"
			DISPATCH_BACKOFF_BASE_SECS="$2"
			shift 2
			;;
		--allowed-conclusions)
			require_option_argument "$@"
			ALLOWED_CONCLUSIONS_CSV="$2"
			shift 2
			;;
		--status-log-prefix)
			require_option_argument "$@"
			STATUS_LOG_PREFIX="$2"
			shift 2
			;;
		--snapshot-only)
			SNAPSHOT_ONLY=1
			shift
			;;
		--dispatch-fail-open)
			DISPATCH_FAIL_OPEN=1
			shift
			;;
		--registration-fail-open)
			REGISTRATION_FAIL_OPEN=1
			shift
			;;
		--field)
			require_option_argument "$@"
			DISPATCH_FIELDS+=("$2")
			shift 2
			;;
		--stop-release-gate)
			STOP_RELEASE_GATE_MODE=1
			shift
			;;
		--alt-model-runner-wait)
			ALT_MODEL_RUNNER_WAIT_MODE=1
			shift
			;;
		--cancel-issue-runs)
			CANCEL_ISSUE_RUNS_MODE=1
			shift
			;;
		--watched-run-id)
			require_option_argument "$@"
			WATCHED_RUN_ID="$2"
			shift 2
			;;
		--runner-wait-reason)
			require_option_argument "$@"
			RUNNER_WAIT_REASON="$2"
			shift 2
			;;
		-h|--help)
			usage
			exit 0
			;;
		*)
			echo "::error::Unknown argument: $1" >&2
			usage
			exit 2
			;;
	esac
done

# --alt-model-runner-wait (issue #10037): inputs come from the environment
# (see dispatch_watch_alt_model_runner_wait). Always exits 0.
if [ "${ALT_MODEL_RUNNER_WAIT_MODE}" = "1" ]; then
	dispatch_watch_alt_model_runner_wait || true
	exit 0
fi

# --cancel-issue-runs (issue #10037): inputs come from the environment (see
# dispatch_watch_cancel_issue_runs). Always exits 0.
if [ "${CANCEL_ISSUE_RUNS_MODE}" = "1" ]; then
	dispatch_watch_cancel_issue_runs || true
	exit 0
fi

# --stop-release-gate (issue #10037): used by the gate's Phase 4 wait when its
# watched review run ended as runner_wait. Cancels the watched child run, then
# stops the gate run (see dispatch_watch_stop_release_gate). Exits 1 when the
# gate is still alive afterwards.
if [ "${STOP_RELEASE_GATE_MODE}" = "1" ]; then
	if ! [[ "${TARGET_REPO}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || ! [[ "${WATCHED_RUN_ID}" =~ ^[0-9]+$ ]]; then
		echo "::error::--stop-release-gate requires --repo <owner/repo> and a numeric --watched-run-id" >&2
		exit 2
	fi
	if timeout 20 gh api -X POST "repos/${TARGET_REPO}/actions/runs/${WATCHED_RUN_ID}/cancel" >/dev/null 2>&1; then
		echo "Cancel requested for watched run #${WATCHED_RUN_ID} (runner wait)"
	else
		echo "::warning::Could not cancel watched run #${WATCHED_RUN_ID} after the runner wait"
	fi
	dispatch_watch_stop_release_gate "${WATCHED_RUN_ID}" "${DISPLAY_NAME:-review}" "${RUNNER_WAIT_REASON:-never_assigned}" || true
	exit 1
fi

if [ -z "${TARGET_REPO}" ] || [ -z "${WORKFLOW_FILE}" ] || [ -z "${REGISTRATION_TIMEOUT_SECS}" ]; then
	echo "::error::--repo, --workflow, and --registration-timeout-secs are required" >&2
	usage
	exit 2
fi

if [ -z "${DISPLAY_NAME}" ]; then
	DISPLAY_NAME="${WORKFLOW_FILE%.yml}"
fi

require_numeric "registration timeout" "${REGISTRATION_TIMEOUT_SECS}"
require_numeric "registration poll interval" "${REGISTRATION_POLL_INTERVAL_SECS}"
require_numeric "dispatch max attempts" "${DISPATCH_MAX_ATTEMPTS}"
require_numeric "dispatch backoff base" "${DISPATCH_BACKOFF_BASE_SECS}"

# Cap on the time one dispatch spends waiting on rate limits (issue #10197);
# 0 turns the wait off. A bad value warns and uses the default instead of
# failing the gate.
DISPATCH_RATE_LIMIT_MAX_WAIT_SECS="${DISPATCH_RATE_LIMIT_MAX_WAIT_SECS:-1500}"
if ! [[ "${DISPATCH_RATE_LIMIT_MAX_WAIT_SECS}" =~ ^[0-9]{1,5}$ ]]; then
	echo "::warning::DISPATCH_RATE_LIMIT_MAX_WAIT_SECS must be an integer (0-99999); using 1500"
	DISPATCH_RATE_LIMIT_MAX_WAIT_SECS=1500
fi
DISPATCH_RATE_LIMIT_MAX_WAIT_SECS=$((10#${DISPATCH_RATE_LIMIT_MAX_WAIT_SECS}))

if [ "${SNAPSHOT_ONLY}" != "1" ]; then
	if [ -z "${COMPLETION_TIMEOUT_SECS}" ]; then
		echo "::error::--completion-timeout-secs is required unless --snapshot-only is set" >&2
		exit 2
	fi
	require_numeric "completion timeout" "${COMPLETION_TIMEOUT_SECS}"
	require_numeric "completion poll interval" "${COMPLETION_POLL_INTERVAL_SECS}"
	require_numeric "max runner wait" "${MAX_RUNNER_WAIT_SECS}"
	# Issue #11042: clamp like e2e_runner_wait_init (180 minutes).
	if [ "${#MAX_RUNNER_WAIT_SECS}" -gt 5 ] || [ "$((10#${MAX_RUNNER_WAIT_SECS}))" -gt 10800 ]; then
		echo "::warning::--max-runner-wait-secs is above 10800; using 10800"
		MAX_RUNNER_WAIT_SECS=10800
	fi
	MAX_RUNNER_WAIT_SECS=$((10#${MAX_RUNNER_WAIT_SECS}))
fi

# Start of the rate-limit cap clock (issue #10197): the pre-dispatch lookup
# below can back off up to 210 s on a rate limit, and that time counts against
# DISPATCH_RATE_LIMIT_MAX_WAIT_SECS so the step budget stays bounded.
DISPATCH_RATE_LIMIT_CLOCK_START_EPOCH="$(date +%s)"
DISPATCH_RATE_LIMIT_RESUME_EPOCH=""
PRE_RUN_ID="0"
PRE_RUN_ID_LOOKUP_OK="false"
if PRE_RUN_ID_RAW="$(gh_api_safe_quiet_print "repos/${TARGET_REPO}/actions/workflows/${WORKFLOW_FILE}/runs?event=workflow_dispatch&per_page=1" --jq '.workflow_runs[0].id // 0')"; then
	PRE_RUN_ID="${PRE_RUN_ID_RAW}"
	PRE_RUN_ID_LOOKUP_OK="true"
fi
if [[ ! "${PRE_RUN_ID}" =~ ^[0-9]+$ ]]; then
	PRE_RUN_ID=0
	PRE_RUN_ID_LOOKUP_OK="false"
fi

REGISTRATION_WINDOW_START_EPOCH="$(date +%s)"
REGISTRATION_WINDOW_FALLBACK_EPOCH="$(( REGISTRATION_WINDOW_START_EPOCH - 1 ))"
REGISTRATION_WINDOW_FALLBACK_UTC="$(date -u -d "@${REGISTRATION_WINDOW_FALLBACK_EPOCH}" +%Y-%m-%dT%H:%M:%SZ)"

if ! dispatch_workflow; then
	if [ "${DISPATCH_FAIL_OPEN}" = "1" ]; then
		echo "run_id=" >> "${GITHUB_OUTPUT}"
		echo "workflow_conclusion=dispatch_failed" >> "${GITHUB_OUTPUT}"
		echo "::warning::${DISPLAY_NAME} dispatch failed; continuing because this check is non-blocking"
		exit 0
	fi
	exit 1
fi

# After a rate-limit wait the fallback window (used when the pre-dispatch
# lookup failed) starts when dispatching resumed, so a run another actor
# created during the wait is not picked as this step's child (#10197).
if [[ "${DISPATCH_RATE_LIMIT_RESUME_EPOCH}" =~ ^[0-9]{1,12}$ ]]; then
	REGISTRATION_WINDOW_FALLBACK_EPOCH="$(( DISPATCH_RATE_LIMIT_RESUME_EPOCH - 1 ))"
	REGISTRATION_WINDOW_FALLBACK_UTC="$(date -u -d "@${REGISTRATION_WINDOW_FALLBACK_EPOCH}" +%Y-%m-%dT%H:%M:%SZ)"
fi

DISPATCH_STARTED_AT="$(date +%s)"
REGISTRATION_DEADLINE=$((DISPATCH_STARTED_AT + REGISTRATION_TIMEOUT_SECS))
# The run id gh returned names this step's own child, so no lookup is needed.
# Release run 51100997092 (attempt 2) created run 51232199594, but the list
# lookup below picked attempt 1's failed child 51108565251 and failed the gate
# within a second. The lookup stays for gh versions that print no run URL.
NEW_ID="${DISPATCH_RETURNED_RUN_ID:-}"
# Created-at floor for the list lookup (issue #11765, gate run 51100997092).
# Without a run URL from gh, a listed run counts as this step's child only
# when it was created at or after the dispatch window start (after a
# rate-limit wait: when dispatching resumed, #10197) minus a 30 s allowance
# for runner/GitHub clock skew. A run created before that, such as an earlier
# gate attempt's already-completed child, yields no id, so the loop below
# keeps polling until the registration deadline instead of watching it. A
# missing or unparseable created_at counts as 0 and is rejected (fail closed).
# Both paths apply this floor and require id > PRE_RUN_ID (0 when the
# pre-dispatch lookup failed). The 30 s allowance only widens the snapshot
# path: when the lookup failed, the API-side created=> cutoff (window start
# minus 1 s, unchanged) still bounds the listing before jq runs. No extra API
# call: the floor is applied to the same listing.
REGISTRATION_CREATED_SKEW_SECS=30
REGISTRATION_CREATED_FLOOR_EPOCH=$(( REGISTRATION_WINDOW_FALLBACK_EPOCH - REGISTRATION_CREATED_SKEW_SECS ))
REGISTRATION_FLOOR_JQ='select(((.created_at // "") | tostring | sub("\\.[0-9]+Z$"; "Z") | (try fromdateiso8601 catch 0)) >= '"${REGISTRATION_CREATED_FLOOR_EPOCH}"')'
REGISTRATION_JQ="[.workflow_runs[] | select(.id > ${PRE_RUN_ID}) | ${REGISTRATION_FLOOR_JQ}] | sort_by(.created_at) | last | .id // empty"
if [ "${PRE_RUN_ID_LOOKUP_OK}" = "true" ]; then
	REGISTRATION_QUERY="repos/${TARGET_REPO}/actions/workflows/${WORKFLOW_FILE}/runs?event=workflow_dispatch&per_page=10"
else
	REGISTRATION_QUERY="repos/${TARGET_REPO}/actions/workflows/${WORKFLOW_FILE}/runs?event=workflow_dispatch&created=>${REGISTRATION_WINDOW_FALLBACK_UTC}&per_page=10"
fi
while [ -z "${NEW_ID}" ] && [ "$(date +%s)" -lt "${REGISTRATION_DEADLINE}" ]; do
	NEW_ID="$(gh_api_safe_quiet_print_read "${REGISTRATION_QUERY}" --jq "${REGISTRATION_JQ}" || echo "")"
	[ -n "${NEW_ID}" ] && break
	sleep "${REGISTRATION_POLL_INTERVAL_SECS}"
done

if [ -z "${NEW_ID}" ]; then
	if [ "${REGISTRATION_FAIL_OPEN}" = "1" ]; then
		echo "run_id=" >> "${GITHUB_OUTPUT}"
		echo "workflow_conclusion=dispatch_not_registered" >> "${GITHUB_OUTPUT}"
		echo "::warning::${DISPLAY_NAME} dispatch did not register; continuing because this check is non-blocking"
		exit 0
	fi
	echo "::error::${DISPLAY_NAME} dispatch did not register"
	exit 1
fi

# Written as soon as the run registers, so a caller's `if: always()` cleanup
# can cancel a run this script stopped watching (completion timeout). `run_id`
# keeps its meaning (written only once the run completes, or in snapshot mode),
# so steps gated on it are unchanged. The release gate's orchestrate-decompose
# cleanup reads this output: a bootstrap left queued past the timeout created
# smoke projects after the gate finished (gates 43445515854, 43590943288,
# 43708007145).
echo "dispatched_run_id=${NEW_ID}" >> "${GITHUB_OUTPUT}"

if [ "${SNAPSHOT_ONLY}" = "1" ]; then
	echo "Registered run #${NEW_ID}"
	RUN_JSON="$(gh_api_safe_quiet_print "repos/${TARGET_REPO}/actions/runs/${NEW_ID}" --jq '{status, conclusion}' || echo "")"
	if [ -z "${RUN_JSON}" ]; then
		RUN_JSON='{}'
		echo "::warning::${DISPLAY_NAME} snapshot query failed for run #${NEW_ID}; child run context unavailable"
	fi
	STATUS="$(printf '%s' "${RUN_JSON}" | jq -r '.status // "unknown"' 2>/dev/null || echo "unknown")"
	CONCLUSION="$(printf '%s' "${RUN_JSON}" | jq -r '.conclusion // ""' 2>/dev/null || echo "")"
	if [ -n "${CONCLUSION}" ]; then
		echo "  snapshot: status=${STATUS} conclusion=${CONCLUSION}"
	else
		echo "  snapshot: status=${STATUS}"
	fi
	echo "run_id=${NEW_ID}" >> "${GITHUB_OUTPUT}"
	if [ "${STATUS}" = "completed" ] && [ -n "${CONCLUSION}" ]; then
		echo "workflow_conclusion=${CONCLUSION}" >> "${GITHUB_OUTPUT}"
	else
		echo "workflow_conclusion=success" >> "${GITHUB_OUTPUT}"
	fi
	echo "workflow_snapshot_status=${STATUS}" >> "${GITHUB_OUTPUT}"
	echo "workflow_snapshot_conclusion=${CONCLUSION}" >> "${GITHUB_OUTPUT}"
	if [ "${STATUS}" = "completed" ] && [ -n "${CONCLUSION}" ] && [ "${CONCLUSION}" != "success" ]; then
		echo "::warning::${DISPLAY_NAME} run #${NEW_ID} is already completed with conclusion=${CONCLUSION}; not waiting because this check is non-blocking"
	fi
	exit 0
fi

echo "Watching run #${NEW_ID}"
COMPLETION_DEADLINE=$((DISPATCH_STARTED_AT + COMPLETION_TIMEOUT_SECS))
# Runner-aware completion clock (issue #11042; see the header). Off (cap 0 or
# DISPATCH_WATCH_RUNNER_CLOCK_ENABLED=false) keeps the deadline above.
WATCH_RUNNER_CLOCK_ON=0
WATCH_RUNNER_CAP_SECS=0
WATCH_RUNNER_SEEN=0
WATCH_RUNNER_CREDIT_SECS=0
if [ "${MAX_RUNNER_WAIT_SECS}" -gt 0 ] && dispatch_watch_runner_clock_enabled; then
	WATCH_RUNNER_CLOCK_ON=1
	WATCH_RUNNER_CAP_SECS="${MAX_RUNNER_WAIT_SECS}"
	COMPLETION_DEADLINE=$((DISPATCH_STARTED_AT + COMPLETION_TIMEOUT_SECS + WATCH_RUNNER_CAP_SECS))
fi
STATUS=""
CONCLUSION=""
# Status-read counters for the completion-timeout diagnosis below (#9706).
WATCH_STATUS_READS=0
WATCH_QUEUED_READS=0
WATCH_SAW_IN_PROGRESS=0
WATCH_DIAG_QUEUED_WHOLE_TIME=0
while [ "$(date +%s)" -lt "${COMPLETION_DEADLINE}" ]; do
	RUN_JSON="$(gh_api_safe_quiet_print_read "repos/${TARGET_REPO}/actions/runs/${NEW_ID}" --jq '{status, conclusion}' || echo "")"
	if [ -n "${RUN_JSON}" ]; then
		STATUS="$(printf '%s' "${RUN_JSON}" | jq -r '.status // ""' 2>/dev/null || echo "")"
		CONCLUSION="$(printf '%s' "${RUN_JSON}" | jq -r '.conclusion // ""' 2>/dev/null || echo "")"
	else
		STATUS=""
		CONCLUSION=""
	fi
	if [ -n "${STATUS}" ]; then
		WATCH_STATUS_READS=$((WATCH_STATUS_READS + 1))
		if [ "${STATUS}" = "queued" ]; then
			WATCH_QUEUED_READS=$((WATCH_QUEUED_READS + 1))
		elif [ "${STATUS}" = "in_progress" ]; then
			WATCH_SAW_IN_PROGRESS=1
		fi
	fi
	# Issue #11042: the first status other than queued/requested starts the
	# run-time watch; the wait before it (at most the cap) is credited.
	if [ "${WATCH_RUNNER_CLOCK_ON}" = "1" ] && [ "${WATCH_RUNNER_SEEN}" = "0" ] && [ -n "${STATUS}" ] \
		&& [ "${STATUS}" != "queued" ] && [ "${STATUS}" != "requested" ]; then
		WATCH_RUNNER_SEEN=1
		WATCH_RUNNER_WAITED_SECS=$(( $(date +%s) - DISPATCH_STARTED_AT ))
		[ "${WATCH_RUNNER_WAITED_SECS}" -ge 0 ] || WATCH_RUNNER_WAITED_SECS=0
		WATCH_RUNNER_CREDIT_SECS="${WATCH_RUNNER_WAITED_SECS}"
		[ "${WATCH_RUNNER_CREDIT_SECS}" -le "${WATCH_RUNNER_CAP_SECS}" ] || WATCH_RUNNER_CREDIT_SECS="${WATCH_RUNNER_CAP_SECS}"
		COMPLETION_DEADLINE=$((DISPATCH_STARTED_AT + COMPLETION_TIMEOUT_SECS + WATCH_RUNNER_CREDIT_SECS))
		echo "DISPATCH_WATCH_RUNNER_CLOCK outcome=started run=${NEW_ID} waited_secs=${WATCH_RUNNER_WAITED_SECS} credit_secs=${WATCH_RUNNER_CREDIT_SECS} cap_secs=${WATCH_RUNNER_CAP_SECS}"
	fi
	if [ -n "${STATUS_LOG_PREFIX}" ]; then
		echo "  ${STATUS_LOG_PREFIX} status=${STATUS} conclusion=${CONCLUSION}"
	else
		echo "  status=${STATUS} conclusion=${CONCLUSION}"
	fi
	if [ "${STATUS}" = "completed" ]; then
		echo "run_id=${NEW_ID}" >> "${GITHUB_OUTPUT}"
		echo "workflow_conclusion=${CONCLUSION}" >> "${GITHUB_OUTPUT}"
		if conclusion_allowed "${CONCLUSION}"; then
			exit 0
		fi
		echo "::error::${DISPLAY_NAME} run #${NEW_ID} concluded ${CONCLUSION}"
		exit 1
	fi
	sleep "${COMPLETION_POLL_INTERVAL_SECS}"
done

# Issue #11042: the clock was on and no runner was seen: the whole cap is
# credited, so the late-assignment window below starts after it.
if [ "${WATCH_RUNNER_CLOCK_ON}" = "1" ] && [ "${WATCH_RUNNER_SEEN}" = "0" ]; then
	WATCH_RUNNER_CREDIT_SECS="${WATCH_RUNNER_CAP_SECS}"
	echo "DISPATCH_WATCH_RUNNER_CLOCK outcome=cap_reached run=${NEW_ID} waited_secs=$(( $(date +%s) - DISPATCH_STARTED_AT )) cap_secs=${WATCH_RUNNER_CAP_SECS}"
fi

# One more status read after the deadline (issue #10541): a run that
# completed during the last poll interval ends the step exactly as the loop's
# completed branch does. A read that fails or is not completed leaves STATUS,
# CONCLUSION and the read counters as the loop left them, so the diagnosis
# below is unchanged. Off with DISPATCH_WATCH_FINAL_READ_ENABLED=false.
if dispatch_watch_final_read_enabled; then
	echo "Completion deadline passed; one final status read of run #${NEW_ID}"
	WATCH_FINAL_RUN_JSON="$(gh_api_safe_quiet_print_read "repos/${TARGET_REPO}/actions/runs/${NEW_ID}" --jq '{status, conclusion}' || echo "")"
	WATCH_FINAL_STATUS=""
	WATCH_FINAL_CONCLUSION=""
	if [ -n "${WATCH_FINAL_RUN_JSON}" ]; then
		WATCH_FINAL_STATUS="$(printf '%s' "${WATCH_FINAL_RUN_JSON}" | jq -r '.status // ""' 2>/dev/null || echo "")"
		WATCH_FINAL_CONCLUSION="$(printf '%s' "${WATCH_FINAL_RUN_JSON}" | jq -r '.conclusion // ""' 2>/dev/null || echo "")"
	fi
	if [ -n "${STATUS_LOG_PREFIX}" ]; then
		echo "  ${STATUS_LOG_PREFIX} status=${WATCH_FINAL_STATUS} conclusion=${WATCH_FINAL_CONCLUSION}"
	else
		echo "  status=${WATCH_FINAL_STATUS} conclusion=${WATCH_FINAL_CONCLUSION}"
	fi
	if [ "${WATCH_FINAL_STATUS}" = "completed" ]; then
		echo "run_id=${NEW_ID}" >> "${GITHUB_OUTPUT}"
		echo "workflow_conclusion=${WATCH_FINAL_CONCLUSION}" >> "${GITHUB_OUTPUT}"
		if conclusion_allowed "${WATCH_FINAL_CONCLUSION}"; then
			exit 0
		fi
		echo "::error::${DISPLAY_NAME} run #${NEW_ID} concluded ${WATCH_FINAL_CONCLUSION}"
		exit 1
	fi
fi

# Completion watch timed out (#9706, follow-up to #9532). In release run
# 43590943288 dispatched children stayed queued for hours with no runner; the
# watcher gave up but nothing cancelled them, so an orphaned child later
# created issues the gate's cleanup could not see. Say whether the run never
# got a runner or was just slow, then cancel it (unless
# DISPATCH_WATCH_CANCEL_ON_TIMEOUT=false). Do not lengthen the timeouts as a
# fix. The `::error::... timed out` line below must stay the last line printed:
# the workflow steps' timeout block extracts the run id from it.
if [ "${WATCH_SAW_IN_PROGRESS}" = "1" ]; then
	echo "::warning::${DISPLAY_NAME} run #${NEW_ID} watch diagnosis: status=in_progress (a runner was assigned; the run was slow); status_reads=${WATCH_STATUS_READS}"
# A trailing failed read leaves STATUS empty: the watcher then cannot claim
# "the whole time" and falls through to the could-not-tell line.
elif [ "${WATCH_STATUS_READS}" -gt 0 ] && [ "${WATCH_QUEUED_READS}" -eq "${WATCH_STATUS_READS}" ] && [ "${STATUS}" = "queued" ]; then
	WATCH_DIAG_QUEUED_WHOLE_TIME=1
	echo "::warning::${DISPLAY_NAME} run #${NEW_ID} watch diagnosis: status=queued the whole time (no runner was assigned); status_reads=${WATCH_STATUS_READS}"
else
	echo "::warning::${DISPLAY_NAME} run #${NEW_ID} watch diagnosis: last status=${STATUS:-unknown} (could not tell queued from in_progress); status_reads=${WATCH_STATUS_READS}"
fi

# Runner-wait classification (issue #10037, G3). One jobs read of the watched
# run. The result is runner_wait only when every job either still waits for a
# runner (status=queued, no runner_name; a job waiting on an environment or
# concurrency group is not a runner wait) or started its first step
# in the last third of the completion budget; an empty jobs list counts only
# when the run was queued the whole time. A job with a runner but no readable
# step start counts as early, a job that already failed never counts as late,
# and a failed read gives timeout: all fail
# closed, so a child that ran early and then failed or overran still fails
# the gate. Printed as DISPATCH_WATCH_RESULT and written as watch_result=.
WATCH_RESULT="timeout"
WATCH_RESULT_REASON="jobs_unreadable"
WATCH_JOBS_COUNT="-"
WATCH_JOBS_QUEUED_NO_RUNNER="-"
# Issue #11042: the window starts after the credited runner wait (0 when the
# runner-aware clock is off, which keeps the old window).
WATCH_TWO_THIRDS_EPOCH=$(( DISPATCH_STARTED_AT + WATCH_RUNNER_CREDIT_SECS + COMPLETION_TIMEOUT_SECS * 2 / 3 ))
# With the clock on, a job whose first step started at or after the runner-wait
# cap also counts as late: the credit is clamped to the cap, so without this a
# runner that came past the cap and then overran would read as ran_early.
if [ "${WATCH_RUNNER_CLOCK_ON}" = "1" ] && [ $(( DISPATCH_STARTED_AT + WATCH_RUNNER_CAP_SECS )) -lt "${WATCH_TWO_THIRDS_EPOCH}" ]; then
	WATCH_TWO_THIRDS_EPOCH=$(( DISPATCH_STARTED_AT + WATCH_RUNNER_CAP_SECS ))
fi
WATCH_JOBS_SUMMARY=""
# Resolve the #10541 switch in this shell before the read below runs in $( ).
dispatch_watch_final_read_enabled || true
if WATCH_JOBS_JSON="$(dispatch_watch_read_watched_jobs "${TARGET_REPO}" "${NEW_ID}")"; then
	WATCH_JOBS_SUMMARY="$(printf '%s' "${WATCH_JOBS_JSON}" | jq -r --argjson two_thirds "${WATCH_TWO_THIRDS_EPOCH}" '
		if (.jobs | type) != "array" then empty else
		[.jobs[] | select(type == "object") | {
			queued_no_runner: (((.status // "") | tostring) == "queued" and (((.runner_name // "") | tostring) == "")),
			has_runner: (((.runner_name // "") | tostring) != ""),
			held_no_runner: (((.status // "") | tostring | IN("waiting", "pending")) and (((.runner_name // "") | tostring) == "")),
			failed: ((((.conclusion // "") | tostring) | IN("failure", "timed_out")) or any(.steps[]?; ((.conclusion // "") | tostring) | IN("failure", "timed_out"))),
			start: ([.steps[]? | (.started_at // empty) | tostring | sub("\\.[0-9]+Z$"; "Z") | (try fromdateiso8601 catch empty)] | min)
		}] as $js
		| [($js | length),
		   ([$js[] | select(.queued_no_runner)] | length),
		   (if ($js | length) > 0 and all($js[]; .queued_no_runner or (.start != null and .start >= $two_thirds and (.failed | not))) then 1 else 0 end),
		   ([$js[] | select(.has_runner or .start != null)] | length),
		   ([$js[] | select(.held_no_runner)] | length)]
		| map(tostring) | join(" ")
		end' 2>/dev/null || true)"
fi
if [[ "${WATCH_JOBS_SUMMARY}" =~ ^([0-9]+)\ ([0-9]+)\ ([01])\ ([0-9]+)\ ([0-9]+)$ ]]; then
	WATCH_JOBS_COUNT="${BASH_REMATCH[1]}"
	WATCH_JOBS_QUEUED_NO_RUNNER="${BASH_REMATCH[2]}"
	if [ "${WATCH_JOBS_COUNT}" -eq 0 ]; then
		if [ "${WATCH_DIAG_QUEUED_WHOLE_TIME}" = "1" ]; then
			WATCH_RESULT="runner_wait"
			WATCH_RESULT_REASON="never_assigned"
		else
			WATCH_RESULT_REASON="no_jobs"
		fi
	elif [ "${BASH_REMATCH[3]}" = "1" ]; then
		WATCH_RESULT="runner_wait"
		if [ "${BASH_REMATCH[4]}" -eq 0 ]; then
			WATCH_RESULT_REASON="never_assigned"
		else
			WATCH_RESULT_REASON="late_assigned"
		fi
	elif [ "${BASH_REMATCH[4]}" -eq 0 ] && [ "${BASH_REMATCH[5]}" -gt 0 ]; then
		# No job got a runner, but not every job is status=queued: held by an
		# environment or a concurrency group, not a runner wait.
		WATCH_RESULT_REASON="held"
	else
		WATCH_RESULT_REASON="ran_early"
	fi
fi
echo "DISPATCH_WATCH_RESULT outcome=${WATCH_RESULT} run=${NEW_ID} reason=${WATCH_RESULT_REASON} jobs=${WATCH_JOBS_COUNT} queued_without_runner=${WATCH_JOBS_QUEUED_NO_RUNNER}"
echo "watch_result=${WATCH_RESULT}" >> "${GITHUB_OUTPUT}"

WATCH_CANCEL_SWITCH="$(printf '%s' "${DISPATCH_WATCH_CANCEL_ON_TIMEOUT:-true}" | tr '[:upper:]' '[:lower:]')"
case "${WATCH_CANCEL_SWITCH}" in
	true)
		if [[ "${NEW_ID}" =~ ^[0-9]+$ ]]; then
			# Bounded like the workflow steps' twin cancel (`timeout 20 gh api`):
			# gh_api_safe retries rate-limit errors on writes for up to ~210 s,
			# which could outlast the step's remaining time and lose the
			# `::error::... timed out` line the workflow cleanup parses.
			if timeout 20 gh api -X POST "repos/${TARGET_REPO}/actions/runs/${NEW_ID}/cancel" >/dev/null 2>&1; then
				echo "Cancel requested for watched run #${NEW_ID} (completion watch timeout)"
			else
				# $? here is the cancel's status: 124 means the 20 s limit hit.
				WATCH_CANCEL_RC=$?
				echo "::warning::Could not cancel watched run #${NEW_ID} after the completion watch timeout (exit ${WATCH_CANCEL_RC})"
			fi
		else
			# The id is not printed here because it is not numeric.
			echo "::warning::Cancel of watched run skipped after the completion watch timeout: run id is not numeric"
		fi
		;;
	false)
		echo "Cancel of watched run #${NEW_ID} skipped (DISPATCH_WATCH_CANCEL_ON_TIMEOUT=false)"
		;;
	*)
		# The value itself is never printed.
		echo "::warning::DISPATCH_WATCH_CANCEL_ON_TIMEOUT is neither true nor false; treating it as false"
		echo "Cancel of watched run #${NEW_ID} skipped (DISPATCH_WATCH_CANCEL_ON_TIMEOUT unrecognised)"
		;;
esac

# Stop the release gate on a runner wait (issue #10037). Off unless the gate
# sets DISPATCH_WATCH_STOP_RELEASE_GATE=true, so other callers are unchanged.
# When the stop lands, the runner kills this step (the job ends cancelled);
# otherwise the step fails below as before.
if [ "${WATCH_RESULT}" = "runner_wait" ] && [ "$(printf '%s' "${DISPATCH_WATCH_STOP_RELEASE_GATE:-false}" | tr '[:upper:]' '[:lower:]')" = "true" ]; then
	dispatch_watch_stop_release_gate "${NEW_ID}" "${DISPLAY_NAME}" "${WATCH_RESULT_REASON}" || true
fi

echo "::error::${DISPLAY_NAME} run #${NEW_ID} timed out"
exit 1
