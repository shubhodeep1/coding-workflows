#!/usr/bin/env bash
# Release CI gate (security finding `release-gate-ignores-actions-ci`,
# issue #6797, re-issued from #6532).
#
# The stable release workflows (test-and-mark-stable.yml, mark-stable.yml)
# used to tag a commit after their own test jobs only, reading the legacy
# combined commit status, which never contains GitHub Actions check-runs. A
# commit whose `CI / lint` aggregate was red, cancelled or never ran could be
# tagged `stable` and shipped to every consumer repository.
#
# Usage:
#   release_ci_gate.sh <owner/repo> <40-hex-sha>
#
# Passes only when the newest `lint` check-run that
#   - was created by the github-actions app,
#   - belongs to a check suite of a `.github/workflows/ci.yml` workflow run
#     whose head_sha is <sha>, and
#   - itself reports head_sha == <sha>
# is `completed` with conclusion `success`. Everything else fails closed.
#
# Exit codes:
#   0  pass
#   1  gate failure: a completed non-success conclusion
#      (reason=conclusion_<value>), a cancelled CI run (reason=ci_cancelled,
#      see below), a CI check-run for a different SHA
#      (sha_mismatch), unreadable or malformed API output (api_unreadable),
#      or no passing check-run before the wait ran out (wait_timeout, with
#      last_state=missing|pending|non_actions_app, then the ci_run* fields and
#      wait_limit_secs described under "Log prefix" below)
#   2  invalid input (reason=invalid_input)
#
# Waiting (bounded, fail closed): while the qualifying check-run is missing,
# queued or in progress, or only a same-name check-run from another app or a
# non-CI workflow exists, the gate polls every RELEASE_CI_GATE_POLL_SECS
# (default 30, 1..300) until RELEASE_CI_GATE_WAIT_SECS (default 1800,
# 0..2400) have elapsed. 0 means a single check without waiting. A completed
# non-success result fails at once.
#
# Run-aware wait (issue #11602): RELEASE_CI_GATE_RUN_WAIT_SECS (default 0 =
# off, 0..14400) is a second, longer limit. It applies to a poll only while
# a CI workflow run for <sha> is queued or in progress (status queued,
# in_progress, waiting, requested or pending), only when it is larger than
# RELEASE_CI_GATE_WAIT_SECS, and never when RELEASE_CI_GATE_WAIT_SECS is 0.
# The clock always runs from the gate's start. When no CI run exists, or
# every CI run has finished (or has an unknown status), the base wait
# applies again, so a finished run without a green `lint` still fails closed
# at the base limit. Test & Mark Stable run 50619055491 failed at 1800 s
# while the ci.yml push run for the SHA was still waiting on runners; its
# `lint` went green 7 minutes later.
#
# Other knobs (defaults live here, §8): RELEASE_CI_GATE_CHECK_NAME (default
# `lint`, the aggregate job id in ci.yml) and RELEASE_CI_GATE_WORKFLOW_PATH
# (default `.github/workflows/ci.yml`). Invalid values fall back to the
# default with a ::warning::.
#
# API budget (§14), per poll: two logical reads, each paginated at 100 per
# page and retried by gh_retry: the CI workflow's runs for <sha>, and the
# commit's check-runs filtered to the check name. No existing release-job
# call returns check-runs, so these cannot be merged with an earlier read.
# Only when the gate fails on a completed non-success conclusion
# (reason=conclusion_*), it reads the same commit check-runs endpoint once
# more, without check_name and with filter=all, to name the CI jobs that
# failed in the ci.yml run that owns the failing check-run (issue #11405).
# That read is fail-open and never changes the outcome: a read or parse
# failure, or an owning check suite that cannot be found, logs
# failed_jobs=unavailable. The pass,
# wait, wait_timeout, sha_mismatch and api_unreadable paths make no extra call.
# The ci_run* fields and the run-aware wait come from the CI workflow runs
# read every poll already makes, so they add no call either.
# Only on reason=ci_cancelled (issue #11519) it makes one more single-attempt,
# fail-open read, GET repos/<repo>/compare/<sha>...stable, to tell whether
# `stable` has moved past the tested commit (superseded=true only when the
# compare status is exactly `ahead`; any other answer or an error logs
# superseded=false).
#
# Cancelled CI (issue #11519): the gate still fails (exit 1), but logs
# reason=ci_cancelled instead of conclusion_* when the aggregate's own
# conclusion is `cancelled` and no failing CI job in its run ended `failure`
# or `timed_out`, or when it is `failure` and every failing CI job in its run
# was `cancelled` (a newer push superseded the run). A `cancelled` aggregate
# whose failed-jobs read is unavailable keeps reason=conclusion_cancelled; a
# `failure` aggregate whose failed-jobs read is unavailable, or that has no
# failing job, keeps reason=conclusion_failure. The ci_cancelled line ends with
# superseded=true|false after the failed_jobs= field; the heal intake skips
# a Test & Mark Stable run only on superseded=true.
#
# Log prefix: RELEASE_CI_GATE. Only fixed tokens and sanitized API values
# ([A-Za-z0-9_.-]) are logged; the token is never printed. On
# reason=conclusion_* the line ends with failed_jobs=<name,...|none|unavailable>
# (github-actions check-runs for the SHA in the check suite of the failing
# check-run whose conclusion is failure, timed_out or cancelled, the aggregate
# itself left out; at most 20 names)
# and, when names were dropped, failed_jobs_truncated=<k>. On
# reason=ci_cancelled the line then ends with superseded=true|false.
# Every `waiting` line, and the `wait_timeout` line after last_state=, carry
# ci_runs=<n> ci_runs_active=<k> ci_run_id=<id|none> ci_run_status=<s|none>
# ci_run_conclusion=<c|none> (CI workflow runs for the SHA; the newest by id
# is described) and wait_limit_secs=<limit that applied to that poll>. The
# ci_run* fields are dropped when they do not pass a strict format check.

set -euo pipefail

RCG_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -f "${RCG_SCRIPT_DIR}/gh_helpers.sh" ]; then
	# shellcheck source=/dev/null
	source "${RCG_SCRIPT_DIR}/gh_helpers.sh" || true
fi
if ! type gh_retry >/dev/null 2>&1; then
	gh_retry()
	{
		"$@"
	}
fi

_rcg_repo="${1:-}"
_rcg_sha="${2:-}"
_rcg_waited=0

_rcg_log()
{
	# $1 outcome, $2 reason, $3 check_run_id, $4 status, $5 conclusion, $6 extra
	local line="RELEASE_CI_GATE repo=${_rcg_repo_log} sha=${_rcg_sha_log} outcome=$1 reason=$2 check_run_id=$3 status=$4 conclusion=$5 waited_secs=${_rcg_waited}${6:+ $6}"
	if [ "$1" = "fail" ]; then
		echo "::error::${line}"
	fi
	echo "${line}"
}

_rcg_repo_log="$(printf '%s' "${_rcg_repo}" | tr -c 'A-Za-z0-9_./-' '_' | cut -c1-200)"
_rcg_sha_log="$(printf '%s' "${_rcg_sha}" | tr -c 'A-Za-z0-9' '_' | cut -c1-64)"

if [ "$#" -ne 2 ] \
	|| ! [[ "${_rcg_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] \
	|| [[ "${_rcg_repo}" =~ (^|/)\.{1,2}(/|$) ]] \
	|| ! [[ "${_rcg_sha}" =~ ^[0-9a-f]{40}$ ]]; then
	_rcg_log fail invalid_input none none none
	exit 2
fi

_rcg_int_env()
{
	# $1 variable name, $2 default, $3 min, $4 max
	local raw="${!1:-}"
	if [ -z "${raw}" ]; then
		printf '%s' "$2"
		return 0
	fi
	if [[ "${raw}" =~ ^[0-9]{1,6}$ ]] && [ "$((10#${raw}))" -ge "$3" ] && [ "$((10#${raw}))" -le "$4" ]; then
		printf '%s' "$((10#${raw}))"
		return 0
	fi
	echo "::warning::RELEASE_CI_GATE $1 is not an integer in $3..$4; using the default $2." >&2
	printf '%s' "$2"
}

RCG_WAIT_SECS="$(_rcg_int_env RELEASE_CI_GATE_WAIT_SECS 1800 0 2400)"
RCG_POLL_SECS="$(_rcg_int_env RELEASE_CI_GATE_POLL_SECS 30 1 300)"
# Issue #11602: default 0 (off) keeps every caller that does not set it
# (mark-stable.yml, the release job's gate, ci.yml's inline tests) as before.
RCG_RUN_WAIT_SECS="$(_rcg_int_env RELEASE_CI_GATE_RUN_WAIT_SECS 0 0 14400)"

RCG_CHECK_NAME="${RELEASE_CI_GATE_CHECK_NAME:-lint}"
if ! [[ "${RCG_CHECK_NAME}" =~ ^[A-Za-z0-9_.-]{1,100}$ ]]; then
	echo "::warning::RELEASE_CI_GATE RELEASE_CI_GATE_CHECK_NAME is not a plain job name; using the default lint." >&2
	RCG_CHECK_NAME="lint"
fi
RCG_WORKFLOW_PATH="${RELEASE_CI_GATE_WORKFLOW_PATH:-.github/workflows/ci.yml}"
if ! [[ "${RCG_WORKFLOW_PATH}" =~ ^\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml$ ]]; then
	echo "::warning::RELEASE_CI_GATE RELEASE_CI_GATE_WORKFLOW_PATH is not a .github/workflows/<file>.yml path; using the default .github/workflows/ci.yml." >&2
	RCG_WORKFLOW_PATH=".github/workflows/ci.yml"
fi
RCG_WORKFLOW_FILE="${RCG_WORKFLOW_PATH##*/}"
# Issue #11519: the branch a cancelled CI run is checked against. A fixed
# constant (no env var): "superseded" means a newer commit landed on stable.
RCG_SUPERSEDE_BRANCH="stable"

RCG_TMP="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/release_ci_gate.XXXXXX")"
trap 'rm -rf "${RCG_TMP}"' EXIT

# Prints "<state>\t<reason>\t<check_run_id>\t<status>\t<conclusion>" for one
# poll. state is pass|fail|wait. A wait result adds a 6th column with the CI
# run summary (ci_runs=... ci_run_conclusion=..., issue #11602). API data is
# untrusted: anything that is not the documented shape is api_unreadable
# (fail closed).
_rcg_poll()
{
	if ! gh_retry gh api --paginate --slurp \
		"repos/${_rcg_repo}/actions/workflows/${RCG_WORKFLOW_FILE}/runs?head_sha=${_rcg_sha}&per_page=100" \
		>"${RCG_TMP}/runs.json" 2>"${RCG_TMP}/runs.err"; then
		printf 'fail\tapi_unreadable\tnone\tnone\tnone\n'
		return 0
	fi
	if ! gh_retry gh api --paginate --slurp \
		"repos/${_rcg_repo}/commits/${_rcg_sha}/check-runs?check_name=${RCG_CHECK_NAME}&filter=all&per_page=100" \
		>"${RCG_TMP}/checks.json" 2>"${RCG_TMP}/checks.err"; then
		printf 'fail\tapi_unreadable\tnone\tnone\tnone\n'
		return 0
	fi
	RCG_SHA="${_rcg_sha}" RCG_NAME="${RCG_CHECK_NAME}" RCG_PATH="${RCG_WORKFLOW_PATH}" \
		RCG_RUNS_FILE="${RCG_TMP}/runs.json" RCG_CHECKS_FILE="${RCG_TMP}/checks.json" \
		python3 -I -B - <<'PY' || printf 'fail\tapi_unreadable\tnone\tnone\tnone\n'
import json
import os
import re
import sys

sha = os.environ["RCG_SHA"]
name = os.environ["RCG_NAME"]
path = os.environ["RCG_PATH"]


def clean(value):
	text = "null" if value is None else str(value)
	return re.sub(r"[^A-Za-z0-9_.-]", "_", text)[:64] or "none"


def diag_value(value):
	return "none" if value is None else clean(value)


def emit(state, reason, run_id="none", status="none", conclusion="none", extra=""):
	fields = [state, reason, run_id, status, conclusion]
	if extra:
		fields.append(extra)
	print("\t".join(fields))
	sys.exit(0)


def load_pages(file_name, key):
	with open(file_name, encoding="utf-8") as handle:
		pages = json.load(handle)
	if not isinstance(pages, list):
		raise ValueError("not a page array")
	items = []
	for page in pages:
		if not isinstance(page, dict) or not isinstance(page.get(key), list):
			raise ValueError("page without " + key)
		for item in page[key]:
			if not isinstance(item, dict):
				raise ValueError("non-object item")
			items.append(item)
	return items


try:
	runs = load_pages(os.environ["RCG_RUNS_FILE"], "workflow_runs")
	checks = load_pages(os.environ["RCG_CHECKS_FILE"], "check_runs")
except (OSError, ValueError, json.JSONDecodeError):
	emit("fail", "api_unreadable")

ci_suites = set()
for run in runs:
	run_path = run.get("path")
	suite = run.get("check_suite_id")
	if (
		run.get("head_sha") == sha
		and isinstance(run_path, str)
		and run_path.split("@", 1)[0] == path
		and isinstance(suite, int)
		and not isinstance(suite, bool)
	):
		ci_suites.add(suite)

# Issue #11602: CI runs for the SHA (same path rule as ci_suites, without
# needing a check suite id). Only these statuses count as active; anything
# else (completed, null, unknown) is not active, so the shorter base wait
# applies (fail closed).
ACTIVE_RUN_STATUSES = {"queued", "in_progress", "waiting", "requested", "pending"}
ci_run_rows = [
	run
	for run in runs
	if run.get("head_sha") == sha
	and isinstance(run.get("path"), str)
	and run.get("path").split("@", 1)[0] == path
]
ci_runs_active = sum(
	1 for run in ci_run_rows if isinstance(run.get("status"), str) and run.get("status") in ACTIVE_RUN_STATUSES
)
ci_run_newest = None
for run in ci_run_rows:
	run_row_id = run.get("id")
	if not isinstance(run_row_id, int) or isinstance(run_row_id, bool):
		continue
	if ci_run_newest is None or run_row_id > ci_run_newest["id"]:
		ci_run_newest = run
if ci_run_newest is None:
	ci_run_newest = {}
ci_extra = " ".join(
	[
		"ci_runs=" + str(len(ci_run_rows)),
		"ci_runs_active=" + str(ci_runs_active),
		"ci_run_id=" + diag_value(ci_run_newest.get("id")),
		"ci_run_status=" + diag_value(ci_run_newest.get("status")),
		"ci_run_conclusion=" + diag_value(ci_run_newest.get("conclusion")),
	]
)


def is_ci_actions(check):
	app = check.get("app")
	suite = check.get("check_suite")
	return (
		isinstance(app, dict)
		and app.get("slug") == "github-actions"
		and isinstance(suite, dict)
		and suite.get("id") in ci_suites
	)


named = [c for c in checks if c.get("name") == name]
ci_named = [c for c in named if is_ci_actions(c)]
candidates = [c for c in ci_named if c.get("head_sha") == sha and isinstance(c.get("id"), int)]

if not candidates:
	if ci_named:
		emit("fail", "sha_mismatch")
	if named:
		# Same name from another app or a non-CI workflow: never counted.
		# Keep waiting for the real CI check-run instead of failing a
		# release because an unrelated check shares the name.
		emit("wait", "non_actions_app", extra=ci_extra)
	emit("wait", "missing", extra=ci_extra)

newest = max(candidates, key=lambda c: c["id"])
run_id = clean(newest["id"])
status = newest.get("status")
conclusion = newest.get("conclusion")
if status != "completed":
	emit("wait", "pending", run_id, clean(status), clean(conclusion), ci_extra)
if conclusion == "success":
	emit("pass", "success", run_id, clean(status), clean(conclusion))
emit("fail", "conclusion_" + clean(conclusion), run_id, clean(status), clean(conclusion))
PY
}

# Prints one log field naming the CI jobs that failed for <sha> (issue
# #11405). Called only after a poll failed with reason=conclusion_*, so the
# runs.json and checks.json that poll read are still in ${RCG_TMP}. Only the
# check suite (one ci.yml run) that owns the failing check-run $1 is listed,
# so a second ci.yml run for the same SHA cannot add its jobs. Observability
# only: every error prints failed_jobs=unavailable and the gate's outcome
# stays. The read makes a single attempt: gh_retry never sleeps after its
# last attempt, so a rate limit or error cannot delay the fail line. With
# filter=all the newest check-run per job name inside that suite decides, so
# a newer same-named job in another suite cannot hide a failed one.
_rcg_failed_jobs()
{
	if ! GH_RETRY_MAX_ATTEMPTS=1 gh_retry gh api --paginate --slurp \
		"repos/${_rcg_repo}/commits/${_rcg_sha}/check-runs?filter=all&per_page=100" \
		>"${RCG_TMP}/all_checks.json" 2>"${RCG_TMP}/all_checks.err"; then
		printf 'failed_jobs=unavailable\n'
		return 0
	fi
	RCG_SHA="${_rcg_sha}" RCG_NAME="${RCG_CHECK_NAME}" RCG_PATH="${RCG_WORKFLOW_PATH}" \
		RCG_RUNS_FILE="${RCG_TMP}/runs.json" RCG_ALL_CHECKS_FILE="${RCG_TMP}/all_checks.json" \
		RCG_GATE_CHECKS_FILE="${RCG_TMP}/checks.json" RCG_FAILED_CHECK_ID="${1:-}" \
		RCG_CANCELLED_ONLY_FILE="${RCG_TMP}/failed_jobs_cancelled_only" \
		python3 -I -B - <<'PY' || printf 'failed_jobs=unavailable\n'
import json
import os
import re

MAX_NAMES = 20
FAILED = {"failure", "timed_out", "cancelled"}

sha = os.environ["RCG_SHA"]
name = os.environ["RCG_NAME"]
path = os.environ["RCG_PATH"]


def clean(value):
	text = "null" if value is None else str(value)
	return re.sub(r"[^A-Za-z0-9_.-]", "_", text)[:64] or "none"


def load_pages(file_name, key):
	with open(file_name, encoding="utf-8") as handle:
		pages = json.load(handle)
	if not isinstance(pages, list):
		raise ValueError("not a page array")
	items = []
	for page in pages:
		if not isinstance(page, dict) or not isinstance(page.get(key), list):
			raise ValueError("page without " + key)
		for item in page[key]:
			if not isinstance(item, dict):
				raise ValueError("non-object item")
			items.append(item)
	return items


try:
	runs = load_pages(os.environ["RCG_RUNS_FILE"], "workflow_runs")
	checks = load_pages(os.environ["RCG_ALL_CHECKS_FILE"], "check_runs")
	gate_checks = load_pages(os.environ["RCG_GATE_CHECKS_FILE"], "check_runs")
except (OSError, ValueError, json.JSONDecodeError):
	print("failed_jobs=unavailable")
	raise SystemExit(0)

# Same CI-suite rule as _rcg_poll.
ci_suites = set()
for run in runs:
	run_path = run.get("path")
	suite = run.get("check_suite_id")
	if (
		run.get("head_sha") == sha
		and isinstance(run_path, str)
		and run_path.split("@", 1)[0] == path
		and isinstance(suite, int)
		and not isinstance(suite, bool)
	):
		ci_suites.add(suite)

# The suite of the check-run the gate judged (check_run_id on the log line).
failed_id = os.environ.get("RCG_FAILED_CHECK_ID", "")
owner_suites = set()
for gate_check in gate_checks:
	gate_suite = gate_check.get("check_suite")
	if (
		isinstance(gate_check.get("id"), int)
		and str(gate_check.get("id")) == failed_id
		and isinstance(gate_suite, dict)
		and gate_suite.get("id") in ci_suites
	):
		owner_suites.add(gate_suite.get("id"))
if len(owner_suites) != 1:
	print("failed_jobs=unavailable")
	raise SystemExit(0)
(owner_suite,) = owner_suites

# Newest check-run (highest id) per job name in the owner suite, as in _rcg_poll.
newest_by_job = {}
for check in checks:
	app = check.get("app")
	suite = check.get("check_suite")
	if not (isinstance(app, dict) and app.get("slug") == "github-actions"):
		continue
	if not (isinstance(suite, dict) and suite.get("id") == owner_suite):
		continue
	if check.get("head_sha") != sha or check.get("name") == name:
		continue
	job = check.get("name")
	check_id = check.get("id")
	if not isinstance(job, str) or not isinstance(check_id, int) or isinstance(check_id, bool):
		continue
	if job not in newest_by_job or check_id > newest_by_job[job]["id"]:
		newest_by_job[job] = check

names = set()
failed_conclusions = set()
for job, check in newest_by_job.items():
	if check.get("conclusion") not in FAILED:
		continue
	names.add(clean(job))
	failed_conclusions.add(check.get("conclusion"))

# Issue #11519: "true" only when at least one job failed and every failing
# job (all of them, not only the names kept under MAX_NAMES) was cancelled;
# "none" when no job failed; "false" when any failing job was not cancelled
# (failure or timed_out). Written only on this path; a missing file reads as
# false.
if not failed_conclusions:
	cancelled_marker = "none"
elif failed_conclusions == {"cancelled"}:
	cancelled_marker = "true"
else:
	cancelled_marker = "false"
try:
	with open(os.environ["RCG_CANCELLED_ONLY_FILE"], "w", encoding="utf-8") as handle:
		handle.write(cancelled_marker)
except (OSError, KeyError):
	pass

ordered = sorted(names)
if not ordered:
	print("failed_jobs=none")
else:
	line = "failed_jobs=" + ",".join(ordered[:MAX_NAMES])
	if len(ordered) > MAX_NAMES:
		line += " failed_jobs_truncated=" + str(len(ordered) - MAX_NAMES)
	print(line)
PY
}

# Prints superseded=true when `stable` is strictly ahead of <sha> (the tested
# commit is an ancestor of stable, which has newer commits), else
# superseded=false (issue #11519). One single-attempt read; never fails and
# never changes the gate's outcome. Only the fixed tokens true/false are
# printed, never API text.
_rcg_superseded()
{
	local compare_status=""
	compare_status="$(GH_RETRY_MAX_ATTEMPTS=1 gh_retry gh api \
		"repos/${_rcg_repo}/compare/${_rcg_sha}...${RCG_SUPERSEDE_BRANCH}?per_page=1" \
		--jq '.status' 2>"${RCG_TMP}/compare.err")" || compare_status=""
	compare_status="$(printf '%s' "${compare_status}" | tr -d '[:space:]')"
	if [ "${compare_status}" = "ahead" ]; then
		printf 'superseded=true\n'
	else
		printf 'superseded=false\n'
	fi
}

_rcg_start="$(date +%s)"
while :; do
	_rcg_result="$(_rcg_poll)"
	_rcg_ci_extra=""
	IFS=$'\t' read -r _rcg_state _rcg_reason _rcg_id _rcg_status _rcg_conclusion _rcg_ci_extra <<<"${_rcg_result}" || true
	# Untrusted summary: drop it unless it has the exact shape (issue #11602).
	# An empty summary means "no active CI run", so the base wait applies.
	if ! [[ "${_rcg_ci_extra}" =~ ^ci_runs=[0-9]+\ ci_runs_active=([0-9]+)\ ci_run_id=[A-Za-z0-9_.-]+\ ci_run_status=[A-Za-z0-9_.-]+\ ci_run_conclusion=[A-Za-z0-9_.-]+$ ]]; then
		_rcg_ci_extra=""
	fi
	_rcg_now="$(date +%s)"
	_rcg_waited=$((_rcg_now - _rcg_start))
	case "${_rcg_state:-}" in
		pass)
			_rcg_log pass "${_rcg_reason}" "${_rcg_id}" "${_rcg_status}" "${_rcg_conclusion}"
			exit 0
			;;
		wait)
			# Issue #11602: the longer run wait applies only while a CI run for
			# the SHA is active, never shortens the base wait, and never turns
			# a single check (base wait 0) into a wait.
			_rcg_limit="${RCG_WAIT_SECS}"
			if [ "${RCG_WAIT_SECS}" -gt 0 ] \
				&& [ "${RCG_RUN_WAIT_SECS}" -gt "${RCG_WAIT_SECS}" ] \
				&& [[ "${_rcg_ci_extra}" =~ \ ci_runs_active=([0-9]{1,6})\  ]] \
				&& [ "$((10#${BASH_REMATCH[1]}))" -gt 0 ]; then
				_rcg_limit="${RCG_RUN_WAIT_SECS}"
			fi
			_rcg_remaining=$((_rcg_limit - _rcg_waited))
			if [ "${_rcg_remaining}" -le 0 ]; then
				_rcg_log fail wait_timeout "${_rcg_id}" "${_rcg_status}" "${_rcg_conclusion}" "last_state=${_rcg_reason}${_rcg_ci_extra:+ ${_rcg_ci_extra}} wait_limit_secs=${_rcg_limit}"
				exit 1
			fi
			_rcg_log waiting "${_rcg_reason}" "${_rcg_id}" "${_rcg_status}" "${_rcg_conclusion}" "${_rcg_ci_extra:+${_rcg_ci_extra} }wait_limit_secs=${_rcg_limit}"
			_rcg_sleep="${RCG_POLL_SECS}"
			if [ "${_rcg_sleep}" -gt "${_rcg_remaining}" ]; then
				_rcg_sleep="${_rcg_remaining}"
			fi
			sleep "${_rcg_sleep}"
			;;
		fail)
			_rcg_jobs_extra=""
			case "${_rcg_reason}" in
				conclusion_*)
					_rcg_jobs_extra="$(_rcg_failed_jobs "${_rcg_id}" 2>/dev/null)" || _rcg_jobs_extra="failed_jobs=unavailable"
					if ! [[ "${_rcg_jobs_extra}" =~ ^failed_jobs=[A-Za-z0-9_.,-]+(\ failed_jobs_truncated=[0-9]+)?$ ]]; then
						_rcg_jobs_extra="failed_jobs=unavailable"
					fi
					# Issue #11519: a cancelled aggregate, or a failed one whose
					# failing jobs were all cancelled, is a superseded CI run, not
					# a red test. Still a gate failure (exit 1 below). A cancelled
					# aggregate with a failing leg that was not cancelled (failure
					# or timed_out) keeps conclusion_cancelled, so a real red leg
					# still files a heal issue. A cancelled aggregate whose leg read
					# is unavailable (empty marker) has no evidence about its legs,
					# so it also keeps conclusion_cancelled (fail closed: the heal
					# intake still files), as a failure aggregate keeps
					# conclusion_failure in the same case.
					_rcg_cancelled_marker=""
					if [ "${_rcg_jobs_extra}" != "failed_jobs=unavailable" ] \
						&& [ -f "${RCG_TMP}/failed_jobs_cancelled_only" ]; then
						_rcg_cancelled_marker="$(cat "${RCG_TMP}/failed_jobs_cancelled_only" 2>/dev/null || true)"
					fi
					_rcg_cancelled_only="false"
					if [ "${_rcg_cancelled_marker}" = "true" ]; then
						_rcg_cancelled_only="true"
					fi
					if { [ "${_rcg_reason}" = "conclusion_cancelled" ] \
						&& { [ "${_rcg_cancelled_marker}" = "none" ] || [ "${_rcg_cancelled_marker}" = "true" ]; }; } \
						|| { [ "${_rcg_reason}" = "conclusion_failure" ] && [ "${_rcg_cancelled_only}" = "true" ]; }; then
						_rcg_reason="ci_cancelled"
						_rcg_superseded_field="$(_rcg_superseded 2>/dev/null)" || _rcg_superseded_field="superseded=false"
						if [ "${_rcg_superseded_field}" != "superseded=true" ]; then
							_rcg_superseded_field="superseded=false"
						fi
						_rcg_jobs_extra="${_rcg_jobs_extra} ${_rcg_superseded_field}"
					fi
					;;
			esac
			_rcg_log fail "${_rcg_reason}" "${_rcg_id}" "${_rcg_status}" "${_rcg_conclusion}" "${_rcg_jobs_extra}"
			exit 1
			;;
		*)
			_rcg_log fail api_unreadable none none none
			exit 1
			;;
	esac
done
