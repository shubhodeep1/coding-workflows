#!/usr/bin/env bash
set -euo pipefail
# Release gate reuse check (promote-cycle plan P3, Refs #11258; issue #11518).
#
# Called by the `resolve-version` job of .github/workflows/test-and-mark-stable.yml,
# step "Check for a reusable cycle gate". It decides whether this release run
# may skip its test jobs because the promote cycle's gate_only smoke gate
# already passed on exactly this commit.
#
# Output (to GITHUB_OUTPUT): gate_reused=true|false, and reused_run=<id> only
# when reused. Every path that is not a full match writes gate_reused=false
# and exits 0, so the full gate runs (fail closed). An unexpected shell error
# exits non-zero; the workflow step is continue-on-error, gate_reused stays
# empty, and empty is not 'true', so the full gate runs then as well.
#
# Log line (contractual prefix):
#   RELEASE_GATE_REUSE outcome=<reused|disabled|not_requested|no_match|too_old|jobs_not_green|read_failed> sha=<sha> run=<id|none>
# The workflow runs this step only when reuse was requested in release mode,
# so a run that did not ask for reuse logs no line at all (the skipped step
# means not requested); `not_requested` appears only when the script runs
# without REUSE_CYCLE_GATE=true or with GATE_ONLY=true.
#
# Trust: only run and job data read from the GitHub REST API with the job's
# github.token. No PR or comment text is read, and no raw response body is
# echoed.
#
# GitHub API audit (§14): the release gate's earlier calls (the `source` job's
# stable tip ref, compare and allowlist contents reads, and `resolve-version`'s
# tag fetch and release tag preflight) cannot return workflow run or job data,
# so there is no existing call to extend. At most two reads: the runs read and,
# for a candidate inside the age limit, one jobs read.

# shellcheck source=scripts/gh_helpers.sh
source "$(dirname "${BASH_SOURCE[0]}")/gh_helpers.sh"

# Local retry budget for the two reads; the step timeout bounds the total.
GH_RETRY_MAX_ATTEMPTS="${GH_RETRY_MAX_ATTEMPTS:-3}"

rgr_sha="${GITHUB_SHA:-}"
rgr_repo="${GITHUB_REPOSITORY:-}"
rgr_server="${GITHUB_SERVER_URL:-https://github.com}"
rgr_tmp_dir=""

# shellcheck disable=SC2317  # invoked through the EXIT trap
_rgr_cleanup()
{
	if [ -n "${rgr_tmp_dir}" ]; then
		rm -rf "${rgr_tmp_dir}"
	fi
}
trap _rgr_cleanup EXIT

# _rgr_finish <outcome> <run|none> [summary-detail]
# Writes the step outputs, the log line and one job summary line, then exits 0.
_rgr_finish()
{
	local outcome="$1" run="$2" detail="${3:-}"
	local out_file="${GITHUB_OUTPUT:-/dev/null}"
	local summary_file="${GITHUB_STEP_SUMMARY:-/dev/null}"
	local log_sha="${rgr_sha}"
	[[ "${log_sha}" =~ ^[0-9a-f]{40}$ ]] || log_sha="invalid"
	if [ "${outcome}" = "reused" ]; then
		printf 'gate_reused=true\n' >> "${out_file}"
		printf 'reused_run=%s\n' "${run}" >> "${out_file}"
		printf '%s\n' "${detail}" >> "${summary_file}"
	else
		printf 'gate_reused=false\n' >> "${out_file}"
		printf 'Full release gate runs (cycle gate reuse outcome=%s).\n' "${outcome}" >> "${summary_file}"
	fi
	echo "RELEASE_GATE_REUSE outcome=${outcome} sha=${log_sha} run=${run}"
	exit 0
}

# 1. Switch: unset/empty means on; any other value than true/false is off.
rgr_enabled="${RELEASE_GATE_REUSE_SMOKE_ENABLED:-true}"
case "${rgr_enabled,,}" in
	true) ;;
	false) _rgr_finish disabled none ;;
	*)
		echo "::warning::RELEASE_GATE_REUSE_SMOKE_ENABLED='${rgr_enabled}' is not true or false; treating cycle gate reuse as disabled (the full gate runs)."
		_rgr_finish disabled none
		;;
esac

rgr_max_hours="${RELEASE_GATE_REUSE_MAX_AGE_HOURS:-72}"
if ! [[ "${rgr_max_hours}" =~ ^[0-9]{1,4}$ ]] || [ "$((10#${rgr_max_hours}))" -eq 0 ]; then
	echo "::warning::RELEASE_GATE_REUSE_MAX_AGE_HOURS='${rgr_max_hours}' is not 1-9999; using 72."
	rgr_max_hours=72
fi
rgr_max_hours=$((10#${rgr_max_hours}))

# 2-3. Only a run that asked for reuse, and never a gate_only run.
if [ "${REUSE_CYCLE_GATE:-false}" != "true" ]; then
	_rgr_finish not_requested none
fi
if [ "${GATE_ONLY:-false}" = "true" ]; then
	_rgr_finish not_requested none
fi

# 4. Inputs to the reads must be well formed before they reach a URL.
if ! [[ "${rgr_sha}" =~ ^[0-9a-f]{40}$ ]] || ! [[ "${rgr_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
	_rgr_finish no_match none
fi
rgr_this_run="${GITHUB_RUN_ID:-0}"
[[ "${rgr_this_run}" =~ ^[0-9]+$ ]] || rgr_this_run=0

rgr_tmp_dir="$(mktemp -d)"
rgr_runs_file="${rgr_tmp_dir}/runs.json"
rgr_jobs_file="${rgr_tmp_dir}/jobs.json"

# 5. Runs read.
if ! gh_api_json_to_file "${rgr_runs_file}" gh api "repos/${rgr_repo}/actions/workflows/test-and-mark-stable.yml/runs?head_sha=${rgr_sha}&status=success&event=workflow_dispatch&per_page=20"; then
	_rgr_finish read_failed none
fi
if ! jq -e '(.workflow_runs | type) == "array"' "${rgr_runs_file}" >/dev/null 2>&1; then
	_rgr_finish read_failed none
fi
rgr_candidate="$(jq -c --arg repo "${rgr_repo}" --arg sha "${rgr_sha}" --argjson self "${rgr_this_run}" '
	[ .workflow_runs[]
		| select(type == "object")
		| select((.repository.full_name // "") == $repo)
		| select((.head_sha // "") == $sha)
		| select(((.display_title // "") | type) == "string")
		| select((.display_title // "") | startswith("Test & Mark Stable Release [cycle:"))
		| select((.status // "") == "completed")
		| select((.conclusion // "") == "success")
		| select((.id | type) == "number" and .id != $self)
	]
	| sort_by(.updated_at // "")
	| last // empty
	| {id: .id, updated_at: (.updated_at // ""), html_url: (.html_url // "")}
' "${rgr_runs_file}" 2>/dev/null || true)"
if [ -z "${rgr_candidate}" ]; then
	_rgr_finish no_match none
fi
rgr_run_id="$(jq -r '.id' <<<"${rgr_candidate}")"
rgr_updated_at="$(jq -r '.updated_at' <<<"${rgr_candidate}")"
rgr_html_url="$(jq -r '.html_url' <<<"${rgr_candidate}")"
if ! [[ "${rgr_run_id}" =~ ^[0-9]+$ ]]; then
	_rgr_finish no_match none
fi

# 6. Age from updated_at (the runs API has no completed_at; a completed run's
# updated_at is its completion time).
rgr_completed_epoch="$(jq -rn --arg t "${rgr_updated_at}" '$t | sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601' 2>/dev/null || true)"
if ! [[ "${rgr_completed_epoch}" =~ ^[0-9]+$ ]]; then
	_rgr_finish read_failed "${rgr_run_id}"
fi
rgr_now="$(date -u +%s)"
rgr_age=$((rgr_now - rgr_completed_epoch))
if [ "${rgr_age}" -lt 0 ]; then
	rgr_age=0
fi
if [ "${rgr_age}" -gt $((rgr_max_hours * 3600)) ]; then
	_rgr_finish too_old "${rgr_run_id}"
fi

# 7. Jobs read: every test job of the smoke gate concluded success.
if ! gh_api_json_to_file "${rgr_jobs_file}" gh api "repos/${rgr_repo}/actions/runs/${rgr_run_id}/jobs?filter=latest&per_page=100"; then
	_rgr_finish read_failed "${rgr_run_id}"
fi
if ! jq -e '(.jobs | type) == "array"' "${rgr_jobs_file}" >/dev/null 2>&1; then
	_rgr_finish read_failed "${rgr_run_id}"
fi
# A matrix job (validate-scripts) is reported once per leg as
# "<job> (<leg>)", so a job matches its name exactly or as "<name> (".
rgr_required_jobs='["e2e-smoke-test","validate-scripts","workflow-log-analysis-test","orphan-workflows-test","orchestrate-decompose-test","validate-standalone-test","clarify-rejects-unsolvable-test","e2e-alt-model-test","validate"]'
if ! jq -e --argjson req "${rgr_required_jobs}" '
	.jobs as $jobs
	| all($req[]; . as $name
		| [ $jobs[] | select(type == "object")
			| select(((.name // "") == $name) or ((.name // "") | startswith($name + " ("))) ] as $matched
		| ($matched | length) > 0 and all($matched[]; (.conclusion // "") == "success"))
' "${rgr_jobs_file}" >/dev/null 2>&1; then
	_rgr_finish jobs_not_green "${rgr_run_id}"
fi

# 8. Reused.
rgr_url_prefix="${rgr_server}/"
if [ "${rgr_html_url#"${rgr_url_prefix}"}" = "${rgr_html_url}" ] || [ -z "${rgr_html_url}" ]; then
	rgr_html_url="${rgr_server}/${rgr_repo}/actions/runs/${rgr_run_id}"
fi
_rgr_finish reused "${rgr_run_id}" "Release gate reused cycle smoke gate run ${rgr_run_id} (${rgr_html_url}), completed ${rgr_updated_at}, for ${rgr_sha}; test jobs skipped."
