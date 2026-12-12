#!/usr/bin/env bash
# shellcheck shell=bash
# Clarify negative-test run lookup and runner-wait deadline of the
# clarify-rejects-unsolvable-test job in .github/workflows/test-and-mark-stable.yml
# (issue #10910, release gate run 47966939488). Used by the step "Wait for
# clarify to flag for clarification", which sources this file from the job's
# checkout (the capture step matches the run inline since #11059;
# clarify_negative_find_run_id serves clarify_negative_wait_extend when no run
# id was captured); a missing file keeps the old behaviour (fail open): a fixed
# 1500 s deadline. Sourcing only defines functions and state.
#
# Why: the wait step's 1500 s deadline counted the time the issue's clarify
# run waited for a runner. In run 47966939488 the clarify job waited 29.5 min
# for a runner and then took 48 s, so the gate failed although clarify works.
# Now, when the deadline passes without a verdict, the wait step asks
# clarify_negative_wait_extend:
#   - the clarify job still waits for a runner: the deadline moves 60 s on
#     (at most one run and one jobs read per 60 s), up to
#     CLARIFY_NEGATIVE_MAX_RUNNER_WAIT_SECS (default 2700, at most 2700 so
#     the step fits the job's timeout-minutes, at least 1500 because the
#     first check runs at the 1500 s deadline) measured from the run's
#     created_at; past the cap it returns 3 (runner wait, not a clarify
#     failure);
#   - the clarify job has started: the deadline becomes started_at + 1500 s;
#   - any read failure, no run, or the budget spent: return 1 (the step
#     fails as before with "Clarify did not act ...").
#
# The reusable clarify.yml has no runs of its own (the issue's run lives under
# internal-clarify.yml, "Internal: AI Clarify", or the consumer wrapper "AI
# Clarify"), so the run is matched on its workflow name, the issue title
# (display_title; both wrappers keep the default run-name for `[E2E ` titles),
# event `issues` and a created window around the issue's creation.
#
# Every GitHub read goes through gh_api_retry (scripts/gh_helpers.sh, #10225);
# API text never reaches the shell except digits and fixed tokens.
# Log lines (stable prefix):
#   CLARIFY_NEGATIVE_WAIT outcome=extended reason=runner_wait queued_secs=<n>
#   CLARIFY_NEGATIVE_WAIT outcome=started_budget started_at=<iso> remaining_secs=<n>
#   CLARIFY_NEGATIVE_WAIT outcome=started_budget_capped queued_secs=<n> remaining_secs=<n> (the wait step)
#   CLARIFY_NEGATIVE_WAIT outcome=budget_spent started_at=<iso>
#   CLARIFY_NEGATIVE_WAIT outcome=fail_open reason=run_lookup_failed|run_not_found|jobs_read_failed|not_waiting
#   CLARIFY_NEGATIVE_WAIT outcome=runner_wait_cap queued_secs=<n> cap_secs=<n> (the wait step)

CNW_BUDGET_SECS=1500
CNW_MAX_RUNNER_WAIT=2700
CNW_RUN_ID=""
CNW_QUEUED_SECS=""
CNW_INITIALISED=0

# Reads CLARIFY_NEGATIVE_MAX_RUNNER_WAIT_SECS (default 2700; non-numeric gives
# 2700, above 2700 is clamped to 2700, below 1500 is raised to 1500) and seeds CNW_RUN_ID from
# CLARIFY_RUN_ID (digits only). Runs once.
clarify_negative_wait_init()
{
	[ "${CNW_INITIALISED}" = "1" ] && return 0
	CNW_INITIALISED=1
	local cnw_cap="${CLARIFY_NEGATIVE_MAX_RUNNER_WAIT_SECS:-2700}"
	if ! [[ "${cnw_cap}" =~ ^[0-9]{1,9}$ ]]; then
		echo "::warning::CLARIFY_NEGATIVE_MAX_RUNNER_WAIT_SECS is not a whole number of seconds; using 2700"
		cnw_cap=2700
	elif [ "$((10#${cnw_cap}))" -gt 2700 ]; then
		echo "::warning::CLARIFY_NEGATIVE_MAX_RUNNER_WAIT_SECS is above 2700; using 2700 so the step fits the job's timeout-minutes"
		cnw_cap=2700
	elif [ "$((10#${cnw_cap}))" -lt "${CNW_BUDGET_SECS}" ]; then
		# The wait step first calls clarify_negative_wait_extend at its fixed
		# 1500 s deadline, so a lower cap could not be checked while the job is
		# still queued: a job that got a runner between the cap and that check
		# would take the started branch instead. Floor it so the cap is honest.
		echo "::warning::CLARIFY_NEGATIVE_MAX_RUNNER_WAIT_SECS is below ${CNW_BUDGET_SECS}; using ${CNW_BUDGET_SECS}, the first point the runner wait is checked"
		cnw_cap="${CNW_BUDGET_SECS}"
	fi
	CNW_MAX_RUNNER_WAIT=$((10#${cnw_cap}))
	CNW_RUN_ID=""
	if [[ "${CLARIFY_RUN_ID:-}" =~ ^[0-9]+$ ]]; then
		CNW_RUN_ID="${CLARIFY_RUN_ID}"
	fi
	return 0
}

# clarify_negative_find_run_id
# Input: TEST_REPO, GITHUB_RUN_ID, CREATED_AFTER_EPOCH (digits), optional PRE
# (digits, a run id baseline). Prints the issue's clarify run id (digits) or
# nothing. Returns 1 on a read failure or without a valid CREATED_AFTER_EPOCH
# (no read is made then). API calls: at most 3 runs-list pages.
clarify_negative_find_run_id()
{
	local cnw_title cnw_from cnw_to cnw_pre=0 cnw_page=1 cnw_json="" cnw_id="" cnw_count=""
	[[ "${CREATED_AFTER_EPOCH:-}" =~ ^[0-9]{1,12}$ ]] || return 1
	[[ "${TEST_REPO:-}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || return 1
	if [[ "${PRE:-}" =~ ^[0-9]{1,18}$ ]]; then
		cnw_pre="${PRE}"
	fi
	# Same title as the "Create unsolvable issue" step.
	cnw_title="[E2E Clarify Negative Test] under-specified task (run ${GITHUB_RUN_ID:-})"
	cnw_from=$(jq -rn --argjson e "${CREATED_AFTER_EPOCH}" '($e - 5) | todate' 2>/dev/null) || return 1
	cnw_to=$(jq -rn --argjson e "${CREATED_AFTER_EPOCH}" '($e + 600) | todate' 2>/dev/null) || return 1
	[[ "${cnw_from}" =~ ^[0-9TZ:-]+$ ]] && [[ "${cnw_to}" =~ ^[0-9TZ:-]+$ ]] || return 1
	while [ "${cnw_page}" -le 3 ]; do
		cnw_json=$(gh_api_retry "repos/${TEST_REPO}/actions/runs?event=issues&per_page=100&created=${cnw_from}..${cnw_to}&page=${cnw_page}" 2>/dev/null) || return 1
		cnw_id=$(printf '%s' "${cnw_json}" | jq -r --arg t "${cnw_title}" --argjson pre "${cnw_pre}" '
			if (.workflow_runs | type) != "array" then error("invalid runs page") else .workflow_runs end
			| [.[] | select((.name | type) == "string" and (.name | test("^(Internal: )?AI Clarify$")))
			       | select(.display_title == $t)
			       | select(.conclusion != "skipped")
			       | select((.id | type) == "number" and .id > $pre)]
			| sort_by(.created_at) | first | .id // empty
		' 2>/dev/null) || return 1
		if [[ "${cnw_id}" =~ ^[0-9]+$ ]]; then
			printf '%s\n' "${cnw_id}"
			return 0
		fi
		cnw_count=$(printf '%s' "${cnw_json}" | jq '.workflow_runs | length' 2>/dev/null) || cnw_count=0
		if ! [[ "${cnw_count}" =~ ^[0-9]+$ ]] || [ "${cnw_count}" -lt 100 ]; then
			break
		fi
		cnw_page=$((cnw_page + 1))
	done
	return 0
}

# clarify_negative_wait_extend
# Called by the wait step only once its DEADLINE has passed without a
# verdict. Reads and writes the globals DEADLINE and CNW_RUN_ID.
# Returns 0 with a later DEADLINE, 3 with CNW_QUEUED_SECS set when the clarify
# job waited for a runner for CNW_MAX_RUNNER_WAIT seconds or more, and 1 when
# the step should fail as before. API calls: 1 run read and 1 jobs read
# (plus at most 3 runs-list pages when the capture step found no run id).
clarify_negative_wait_extend()
{
	local cnw_now cnw_run="" cnw_jobs="" cnw_state="" cnw_kind="" cnw_created="" cnw_started="" cnw_queued=0 cnw_cand=0 cnw_iso=""
	clarify_negative_wait_init
	cnw_now=$(date +%s)
	[[ "${cnw_now}" =~ ^[0-9]+$ ]] || return 1
	if [ -z "${CNW_RUN_ID}" ]; then
		if ! CNW_RUN_ID=$(clarify_negative_find_run_id); then
			CNW_RUN_ID=""
			echo "CLARIFY_NEGATIVE_WAIT outcome=fail_open reason=run_lookup_failed"
			return 1
		fi
		[[ "${CNW_RUN_ID}" =~ ^[0-9]+$ ]] || CNW_RUN_ID=""
		if [ -z "${CNW_RUN_ID}" ]; then
			echo "CLARIFY_NEGATIVE_WAIT outcome=fail_open reason=run_not_found"
			return 1
		fi
	fi
	if ! cnw_run=$(gh_api_retry "repos/${TEST_REPO}/actions/runs/${CNW_RUN_ID}" 2>/dev/null) \
		|| ! cnw_jobs=$(gh_api_retry "repos/${TEST_REPO}/actions/runs/${CNW_RUN_ID}/jobs?per_page=30" 2>/dev/null) \
		|| ! cnw_state=$(printf '%s\n%s\n' "${cnw_run}" "${cnw_jobs}" | jq -rs '
			def ep: if type == "string" then (try (sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601 | floor) catch null) else null end;
			def waiting: (. // "") as $s | ["queued", "waiting", "pending", "requested"] | any(.[]; . == $s);
			if length != 2 or (.[0] | type) != "object" or (.[1].jobs | type) != "array" then error("invalid response") else . end
			| .[0] as $run | .[1].jobs as $jobs
			| ($run.created_at | ep) as $created
			| ([$jobs[] | select(((.name // "") | tostring) | test("^clarify( / clarify)?$"; "i"))] | first) as $job
			| if $created == null then error("no created_at")
			  elif $job == null then (if $run.status != "completed" then "queued \($created) 0" else "other \($created) 0" end)
			  elif ($job.status | waiting) then "queued \($created) 0"
			  elif ($job.status == "in_progress" or ($job.status == "completed" and ((($job.conclusion // "") as $c | ["skipped", "cancelled"] | any(.[]; . == $c)) | not)))
			       and (($job.started_at | ep) != null) then
			    ([($job.started_at | ep), ([$job.steps[]? | .started_at | ep | select(. != null)] | min // 0)] | max) as $st
			    | "started \($created) \($st)"
			  else "other \($created) 0" end
		' 2>/dev/null); then
		echo "CLARIFY_NEGATIVE_WAIT outcome=fail_open reason=jobs_read_failed"
		return 1
	fi
	read -r cnw_kind cnw_created cnw_started <<< "${cnw_state}"
	if ! [[ "${cnw_created}" =~ ^[0-9]+$ ]] || ! [[ "${cnw_started}" =~ ^[0-9]+$ ]]; then
		echo "CLARIFY_NEGATIVE_WAIT outcome=fail_open reason=jobs_read_failed"
		return 1
	fi
	case "${cnw_kind}" in
		queued)
			cnw_queued=$(( cnw_now - cnw_created ))
			[ "${cnw_queued}" -ge 0 ] || cnw_queued=0
			if [ "${cnw_queued}" -ge "${CNW_MAX_RUNNER_WAIT}" ]; then
				CNW_QUEUED_SECS="${cnw_queued}"
				return 3
			fi
			# Next check in 60 s, or at the cap if that comes first.
			cnw_cand=$(( cnw_now + 60 ))
			if [ $(( cnw_created + CNW_MAX_RUNNER_WAIT )) -lt "${cnw_cand}" ]; then
				cnw_cand=$(( cnw_created + CNW_MAX_RUNNER_WAIT ))
			fi
			[ "${cnw_cand}" -gt "${cnw_now}" ] || cnw_cand=$(( cnw_now + 1 ))
			DEADLINE="${cnw_cand}"
			echo "CLARIFY_NEGATIVE_WAIT outcome=extended reason=runner_wait queued_secs=${cnw_queued}"
			return 0
			;;
		started)
			cnw_iso=$(jq -rn --argjson e "${cnw_started}" '$e | todate' 2>/dev/null) || cnw_iso=""
			[[ "${cnw_iso}" =~ ^[0-9TZ:-]+$ ]] || cnw_iso="unknown"
			cnw_cand=$(( cnw_started + CNW_BUDGET_SECS ))
			if [ "${cnw_cand}" -gt "${cnw_now}" ]; then
				DEADLINE="${cnw_cand}"
				echo "CLARIFY_NEGATIVE_WAIT outcome=started_budget started_at=${cnw_iso} remaining_secs=$(( cnw_cand - cnw_now ))"
				return 0
			fi
			echo "CLARIFY_NEGATIVE_WAIT outcome=budget_spent started_at=${cnw_iso}"
			return 1
			;;
	esac
	echo "CLARIFY_NEGATIVE_WAIT outcome=fail_open reason=not_waiting"
	return 1
}
