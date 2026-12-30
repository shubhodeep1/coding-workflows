#!/usr/bin/env bash

# gh_api_safe_call_is_read ARGS...
#
# Returns 0 when the `gh api` arguments describe a read and 1 when they
# describe a write. A call is a write when it sets a method other than GET
# or HEAD (`-X <m>`, `-X<m>`, `--method <m>`, `--method=<m>`) or carries any request
# body flag (`-f`, `-F`, `--field`, `--raw-field`, `--input`), even next to
# `-X GET` or `-X HEAD`. gh_api_safe retries transient errors only for reads: a retried
# POST/PATCH whose first attempt reached GitHub could repeat a workflow
# dispatch or a comment.
gh_api_safe_call_is_read()
{
	local expect_method=0
	local skip_value=0
	local arg=""
	local method=""
	for arg in "$@"; do
		if [ "${skip_value}" = "1" ]; then
			skip_value=0
			continue
		fi
		if [ "${expect_method}" = "1" ]; then
			expect_method=0
			method="$(printf '%s' "${arg}" | tr '[:lower:]' '[:upper:]')"
			if [ "${method}" != "GET" ] && [ "${method}" != "HEAD" ]; then
				return 1
			fi
			continue
		fi
		case "${arg}" in
			-X|--method)
				expect_method=1
				;;
			--method=*|-X?*)
				if [ "${arg#--method=}" != "${arg}" ]; then
					method="${arg#--method=}"
				else
					method="${arg#-X}"
				fi
				method="$(printf '%s' "${method}" | tr '[:lower:]' '[:upper:]')"
				if [ "${method}" != "GET" ] && [ "${method}" != "HEAD" ]; then
					return 1
				fi
				;;
			-f|-F|--field|--raw-field|--input|-f?*|-F?*|--field=*|--raw-field=*|--input=*)
				return 1
				;;
			-q|--jq|-t|--template|-H|--header|-p|--preview|--hostname|--cache)
				skip_value=1
				;;
		esac
	done
	# A trailing `-X` / `--method` with no value is treated as a write.
	if [ "${expect_method}" = "1" ]; then
		return 1
	fi
	return 0
}

# gh_api_safe_stderr_is_transient ERR_FILE
#
# Returns 0 when the captured stderr names a transient failure: any
# `HTTP 5xx` status (500-599, as in the shared classifiers in
# scripts/gh_api_retry.py and scripts/gh_helpers.sh), a bare 502/503/504 (only
# as whole words, so a run ID, URL or commit SHA that contains "502" does not
# count), a connection reset, an i/o or header timeout, a TLS handshake
# timeout, or an EOF (matched as a whole word).
gh_api_safe_stderr_is_transient()
{
	local err_file="$1"
	if [ ! -s "${err_file}" ]; then
		return 1
	fi
	if grep -Eqi 'HTTP 5[0-9][0-9]|(^|[^[:alnum:]_])(502|503|504)([^[:alnum:]_]|$)|connection reset|i/o timeout|timeout awaiting|TLS handshake timeout|unexpected EOF|(^|[^[:alnum:]_])EOF([^[:alnum:]_]|$)' "${err_file}" 2>/dev/null; then
		return 0
	fi
	return 1
}

# gh_api_safe ARGS...
#
# Runs `gh api ARGS...` and stores its stdout in GH_API_SAFE_OUTPUT.
# Retries share one budget of 4 attempts:
# - a rate-limit error is retried for every call, waiting RATE_LIMIT_BACKOFF
#   (30 s, doubling up to 120 s), as before;
# - a transient error (see gh_api_safe_stderr_is_transient) is retried only
#   for reads (see gh_api_safe_call_is_read), waiting 5, 10, then 20 s, and
#   logs `GH_API_SAFE_RETRY attempt=<n>/<max> class=transient` to stderr,
#   also in quiet mode (the line carries no arguments, endpoint or token).
# Any other failure, and a transient failure on a write, fails at once.
#
# With GH_API_SAFE_USE_READ_TOKEN=1 (default 0, set inline by polling call
# sites, e.g. through gh_api_safe_quiet_print_read), a read is first tried
# once with the job token (gh_api_safe_job_token_read, issue #9888); when
# that does not succeed, the PAT loop above runs exactly as before.
#
# This helper stays self-contained on purpose and does not source
# scripts/gh_helpers.sh (gh_retry_to_file / gh_api_retry): it is sourced by
# release jobs and scripts/dispatch_and_watch_workflow_run.sh, where
# gh_helpers.sh may not be staged.
gh_api_safe()
{
	local output=""
	local err_file
	local quiet_stderr="${GH_API_SAFE_QUIET_STDERR:-0}"
	local attempt=1
	local max_attempts=4
	local is_read=1
	local transient_retries=0
	local transient_backoff=5
	GH_API_SAFE_OUTPUT=""
	gh_api_safe_call_is_read "$@" || is_read=0
	if [ -z "${RATE_LIMIT_BACKOFF+x}" ] || [[ ! "${RATE_LIMIT_BACKOFF}" =~ ^[0-9]+$ ]]; then
		RATE_LIMIT_BACKOFF=0
	fi
	# Opt-in (issue #9888): try a read once with the job token first.
	if [ "${GH_API_SAFE_USE_READ_TOKEN:-0}" = "1" ] && [ "${is_read}" = "1" ]; then
		if output="$(gh_api_safe_job_token_read "$@")"; then
			RATE_LIMIT_BACKOFF=0
			GH_API_SAFE_OUTPUT="${output}"
			return 0
		fi
	fi
	err_file="$(mktemp)"
	while true; do
		if output="$(gh api "$@" 2>"${err_file}")"; then
			RATE_LIMIT_BACKOFF=0
			GH_API_SAFE_OUTPUT="${output}"
			rm -f "${err_file}"
			return 0
		fi

		if grep -qi "rate limit" "${err_file}" 2>/dev/null; then
			if [ "${attempt}" -ge "${max_attempts}" ]; then
				rm -f "${err_file}"
				return 1
			fi
			if [ "${RATE_LIMIT_BACKOFF}" -eq 0 ]; then
				RATE_LIMIT_BACKOFF=30
			elif [ "${RATE_LIMIT_BACKOFF}" -lt 120 ]; then
				RATE_LIMIT_BACKOFF=$((RATE_LIMIT_BACKOFF * 2))
			fi
			: > "${err_file}"
			sleep "${RATE_LIMIT_BACKOFF}"
			attempt=$((attempt + 1))
			continue
		fi

		if [ "${is_read}" = "1" ] && [ "${attempt}" -lt "${max_attempts}" ] && gh_api_safe_stderr_is_transient "${err_file}"; then
			transient_retries=$((transient_retries + 1))
			case "${transient_retries}" in
				1) transient_backoff=5 ;;
				2) transient_backoff=10 ;;
				*) transient_backoff=20 ;;
			esac
			echo "GH_API_SAFE_RETRY attempt=${attempt}/${max_attempts} class=transient" >&2
			: > "${err_file}"
			sleep "${transient_backoff}"
			attempt=$((attempt + 1))
			continue
		fi

		if [ -s "${err_file}" ]; then
			if [ "${quiet_stderr}" != "1" ]; then
				echo "::error::gh api call failed: $*"
				cat "${err_file}" >&2
			fi
		fi
		rm -f "${err_file}"
		return 1
	done
}

gh_api_safe_print()
{
	if gh_api_safe "$@"; then
		printf '%s' "${GH_API_SAFE_OUTPUT}"
		return 0
	fi

	return 1
}

gh_api_safe_quiet()
{
	GH_API_SAFE_QUIET_STDERR=1 gh_api_safe "$@"
}

gh_api_safe_quiet_print()
{
	if GH_API_SAFE_QUIET_STDERR=1 gh_api_safe "$@"; then
		printf '%s' "${GH_API_SAFE_OUTPUT}"
		return 0
	fi

	return 1
}

# gh_api_safe_job_token_read ARGS...
#
# The release-gate twin of gh_read in scripts/gh_helpers.sh (issue #9888);
# this file stays self-contained (see gh_api_safe). Runs `gh api ARGS...`
# once with the job's GITHUB_TOKEN (GH_READ_TOKEN) and prints its stdout,
# with the same rules as gh_read:
# - reads only (gh_api_safe_call_is_read; the graphql endpoint is refused);
# - same repository only, judged from the `repos/<owner>/<repo>` endpoint;
# - the GH_READ_TOKEN_ENABLED kill switch (default true) and the same
#   per-job latch file, written on a 401 or a non-rate-limit 403;
# - xtrace off while the token is in use; gh's stderr is never replayed;
# - the job-token call is marked GH_CALL_COUNTER_TOKEN_KIND=github_token for
#   the call counter (issue #9887);
# - one `GH_READ_FALLBACK reason=<401|403|404|rate_limit|error>
#   caller=<script>` line to stderr when the job token fails (`error` for a
#   5xx, network or other non-HTTP failure, which does not latch).
# Returns 0 with the output on success; 2 for a call that is not a read
# (gh is not run); 3 when the caller should use the PAT (feature off, no
# token, latch set, another repository, or a logged 401/403/404/rate-limit
# fallback); 1 on any other failure (logged as reason=error). gh_api_safe
# runs its PAT loop on every non-zero result, so a job-token failure never
# fails a read the PAT can answer. Makes at most one API call. xtrace is switched off before
# anything reads GH_READ_TOKEN and restored on return.
# With GH_APP_READ_ENABLED=true (default false) the App step
# (_gh_api_safe_app_token_read_run, issue #12485) runs first, giving the
# order App token, job token, then gh_api_safe's PAT loop; such a call makes
# at most three API calls (App, one reset probe after an App primary rate
# limit, job token) and still exactly one when the switch is off.
gh_api_safe_job_token_read()
{
	local job_token_read_xtrace=0 job_token_read_rc=0
	case "$-" in
		*x*) job_token_read_xtrace=1 ;;
	esac
	{ set +x; } 2>/dev/null
	_gh_api_safe_job_token_read_run "$@" || job_token_read_rc=$?
	if [ "${job_token_read_xtrace}" = "1" ]; then
		set -x
	fi
	return "${job_token_read_rc}"
}

_gh_api_safe_job_token_read_run()
{
	local arg="" endpoint="" target_repo="" skip_value=0 rc=0 xtrace_was_on=0 reason=""
	local out_file="" err_file="" latch_key="" latch_file="" caller="" caller_idx=1
	if ! gh_api_safe_call_is_read "$@"; then
		echo "gh_api_safe_job_token_read: refused a call that is not a read" >&2
		return 2
	fi
	for arg in "$@"; do
		if [ "${skip_value}" = "1" ]; then
			skip_value=0
			continue
		fi
		case "${arg}" in
			-X|--method|-q|--jq|-t|--template|-H|--header|-p|--preview|--hostname|--cache)
				skip_value=1
				;;
			-*)
				;;
			*)
				endpoint="${arg}"
				break
				;;
		esac
	done
	case "${endpoint#/}" in
		graphql|graphql\?*)
			echo "gh_api_safe_job_token_read: refused a call that is not a read" >&2
			return 2
			;;
	esac
	# App step (issue #12485): App token first; rc 10 means "next token",
	# and the job-token code below then runs unchanged.
	local app_step_rc=0
	_gh_api_safe_app_token_read_run "${endpoint}" "$@" || app_step_rc=$?
	if [ "${app_step_rc}" -eq 0 ]; then
		return 0
	fi
	local read_token_enabled="${GH_READ_TOKEN_ENABLED:-true}"
	case "${read_token_enabled,,}" in
		false|0|no|off) return 3 ;;
	esac
	[ -n "${GH_READ_TOKEN:-}" ] || return 3
	latch_key="${GITHUB_RUN_ID:-local}_${GITHUB_RUN_ATTEMPT:-1}_${GITHUB_JOB:-job}"
	latch_key="${latch_key//[^A-Za-z0-9_.-]/_}"
	latch_file="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/gh_read_refused_${latch_key}"
	[ ! -e "${latch_file}" ] || return 3
	if [[ "${endpoint}" =~ ^/?repos/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)([/?#]|$) ]]; then
		target_repo="${BASH_REMATCH[1]}/${BASH_REMATCH[2]}"
	fi
	if [ -z "${target_repo}" ] || [ -z "${GITHUB_REPOSITORY:-}" ] || [ "${target_repo,,}" != "${GITHUB_REPOSITORY,,}" ]; then
		return 3
	fi
	out_file="$(mktemp)" || return 3
	if ! err_file="$(mktemp)"; then
		rm -f "${out_file}"
		return 3
	fi
	case "$-" in
		*x*) xtrace_was_on=1 ;;
	esac
	{ set +x; } 2>/dev/null
	GH_CALL_COUNTER_TOKEN_KIND=github_token GH_TOKEN="${GH_READ_TOKEN}" GITHUB_TOKEN="${GH_READ_TOKEN}" gh api "$@" >"${out_file}" 2>"${err_file}" || rc=$?
	if [ "${xtrace_was_on}" = "1" ]; then
		set -x
	fi
	if [ "${rc}" -eq 0 ]; then
		cat "${out_file}"
		rm -f "${out_file}" "${err_file}"
		return 0
	fi
	if grep -qiE 'rate limit|abuse detection|secondary rate|HTTP 429' "${err_file}" 2>/dev/null; then
		reason="rate_limit"
	elif grep -q 'HTTP 401' "${err_file}" 2>/dev/null; then
		reason="401"
	elif grep -q 'HTTP 403' "${err_file}" 2>/dev/null; then
		reason="403"
	elif grep -q 'HTTP 404' "${err_file}" 2>/dev/null; then
		reason="404"
	fi
	rm -f "${out_file}" "${err_file}"
	local other_failure=0
	if [ -z "${reason}" ]; then
		reason="error"
		other_failure=1
	fi
	if [ "${reason}" = "401" ] || [ "${reason}" = "403" ]; then
		: > "${latch_file}" 2>/dev/null || true
	fi
	while [ "${caller_idx}" -lt "${#BASH_SOURCE[@]}" ]; do
		caller="$(basename -- "${BASH_SOURCE[${caller_idx}]:-}" 2>/dev/null || true)"
		if [ -n "${caller}" ] && [ "${caller}" != "comprehensive_test_and_release_gh_api.sh" ]; then
			break
		fi
		caller=""
		caller_idx=$((caller_idx + 1))
	done
	caller="${caller//[^A-Za-z0-9_.-]/}"
	echo "GH_READ_FALLBACK reason=${reason} caller=${caller:-unknown}" >&2
	if [ "${other_failure}" = "1" ]; then
		return 1
	fi
	return 3
}

# _gh_api_safe_app_token_read_run ENDPOINT ARGS...
#
# The App step of the twin (issue #12485, Refs #12405), the self-contained
# mirror of _gh_read_app_try in scripts/gh_helpers.sh for `gh api` reads.
# ENDPOINT is the endpoint already parsed by the caller; ARGS are the
# `gh api` arguments. The caller has already refused writes and graphql and
# turned xtrace off.
# - Runs only when GH_APP_READ_ENABLED (default false) is `true` (any case);
#   otherwise returns 10 at once (no file read, no log line).
# - Same repository only (repos/<owner>/<repo> equal to GITHUB_REPOSITORY);
#   secrets and variables endpoints stay off the App token.
# - The same per-job latch files as gh_read under RUNNER_TEMP:
#   gh_read_app_refused_<key> (401 / permission 403, rest of the job) and
#   gh_read_app_limited_<key> (one integer epoch, a rate limit until then).
# - The token folder (GH_APP_READ_TOKEN_DIR, default
#   ${RUNNER_TEMP:-/tmp}/gh-app-read) follows the rules of
#   scripts/gh_app_read_token.sh; fewer than 300 s left runs its `refresh`
#   (at most once per 300 s), forwarding only its `GH_APP_READ_TOKEN ` line
#   to stderr; its `::add-mask::` lines go only to _GH_API_SAFE_APP_MASK_FD
#   (see below), never to a stream a caller may capture. Inside Actions
#   without that fd no refresh runs: the current token is used until it
#   expires and the job token takes over.
# - The App call carries GH_CALL_COUNTER_TOKEN_KIND=other. A primary rate
#   limit reads the reset from one `gh api -i repos/<repo>` header probe made
#   with the App token (bounded to an hour, else 300 s); a secondary limit
#   latches 60 s. A 404 or any other error writes no latch.
# - Every App failure logs `GH_READ_FALLBACK reason=<r> caller=<c> token=app`.
# Returns 0 with the App output printed, or 10 for "use the next token".
# The helper folder is resolved once, when this file is sourced, so a later
# `cd` in the caller cannot hide gh_app_read_token.sh from the refresh.
_GH_API_SAFE_APP_HELPER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || echo "scripts")"
# Review of #12485: a copy of the step's stderr, taken once when this file is
# sourced and only inside Actions with GH_APP_READ_ENABLED=true (any case),
# carries the refreshed token's `::add-mask::` line to the runner, so a
# caller that captures this helper's stderr never holds the token. Without
# it (switch off at source time, outside Actions) the line is dropped. A
# stderr that is /dev/null or a regular file at source time is not the
# step's stderr, so no fd is taken from it, and inside Actions the refresh
# below is then skipped.
if [ -z "${_GH_API_SAFE_APP_MASK_FD:-}" ] && [ "${GITHUB_ACTIONS:-false}" = "true" ]; then
	_gh_api_safe_app_mask_switch="${GH_APP_READ_ENABLED:-false}"
	if [ "${_gh_api_safe_app_mask_switch,,}" = "true" ] && : >&2 \
		&& ! [ /dev/fd/2 -ef /dev/null ] && ! [ -f /dev/fd/2 ]; then
		exec {_GH_API_SAFE_APP_MASK_FD}>&2 || _GH_API_SAFE_APP_MASK_FD=""
	fi
	unset _gh_api_safe_app_mask_switch
fi
_gh_api_safe_app_token_read_run()
{
	local app_endpoint="${1:-}" app_switch="${GH_APP_READ_ENABLED:-false}"
	shift || true
	[ "${app_switch,,}" = "true" ] || return 10
	local app_repo="" app_path="" app_run_key="" app_refused="" app_limited="" app_now="" app_until=""
	if [[ "${app_endpoint}" =~ ^/?repos/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)([/?#]|$) ]]; then
		app_repo="${BASH_REMATCH[1]}/${BASH_REMATCH[2]}"
	fi
	if [ -z "${app_repo}" ] || [ -z "${GITHUB_REPOSITORY:-}" ] || [ "${app_repo,,}" != "${GITHUB_REPOSITORY,,}" ]; then
		return 10
	fi
	app_path="${app_endpoint#/}"
	app_path="${app_path%%\?*}"
	case "${app_path}" in
		*/secrets|*/secrets/*|*/variables|*/variables/*) return 10 ;;
	esac
	app_run_key="${GITHUB_RUN_ID:-local}_${GITHUB_RUN_ATTEMPT:-1}_${GITHUB_JOB:-job}"
	app_run_key="${app_run_key//[^A-Za-z0-9_.-]/_}"
	app_refused="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/gh_read_app_refused_${app_run_key}"
	app_limited="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/gh_read_app_limited_${app_run_key}"
	[ ! -e "${app_refused}" ] || return 10
	if [ -e "${app_limited}" ]; then
		app_now="$(date +%s)"
		app_until=""
		if [ -f "${app_limited}" ] && [ ! -L "${app_limited}" ]; then
			app_until="$(head -c 32 -- "${app_limited}" 2>/dev/null || true)"
		fi
		if [[ "${app_until}" =~ ^[0-9]{1,15}$ ]] && [ $(( 10#${app_until} )) -gt "${app_now}" ]; then
			return 10
		fi
		rm -f -- "${app_limited}" 2>/dev/null || true
	fi
	local app_root="${RUNNER_TEMP:-/tmp}" app_dir=""
	app_dir="${GH_APP_READ_TOKEN_DIR:-${app_root%/}/gh-app-read}"
	case "${app_root}" in /*) ;; *) return 10 ;; esac
	if [[ "${app_dir}" =~ [[:cntrl:]] ]] || [[ "${app_root}" =~ [[:cntrl:]] ]]; then
		return 10
	fi
	case "${app_dir}" in
		"${app_root%/}"/?*) ;;
		*) return 10 ;;
	esac
	case "${app_dir}" in
		*/../*|*/./*|*/..|*/.|*//*) return 10 ;;
	esac
	if [ ! -d "${app_dir}" ] || [ -L "${app_dir}" ]; then
		return 10
	fi
	if [ ! -f "${app_dir}/token" ] || [ -L "${app_dir}/token" ] || [ ! -s "${app_dir}/token" ]; then
		return 10
	fi
	local app_expires="" app_last="" app_helper="" app_log=""
	app_now="$(date +%s)"
	app_expires="$(head -c 32 -- "${app_dir}/expires_epoch" 2>/dev/null || true)"
	[[ "${app_expires}" =~ ^[0-9]{1,15}$ ]] || app_expires=""
	app_last="$(head -c 32 -- "${app_dir}/last_attempt" 2>/dev/null || true)"
	[[ "${app_last}" =~ ^[0-9]{1,15}$ ]] || app_last=""
	if { [ -z "${app_expires}" ] || [ $(( 10#${app_expires} - app_now )) -lt 300 ]; } \
		&& { [ -z "${app_last}" ] || [ $(( app_now - 10#${app_last} )) -ge 300 ]; }; then
		app_helper="${_GH_API_SAFE_APP_HELPER_DIR:-scripts}/gh_app_read_token.sh"
		if [ ! -f "${app_helper}" ] || [ ! -r "${app_helper}" ]; then
			# No copy next to this file: use the helper `fetch` recorded in its
			# folder (same checks as _gh_read_app_recorded_helper in gh_helpers.sh).
			app_helper=""
			if [ -f "${app_dir}/helper_path" ] && [ ! -L "${app_dir}/helper_path" ]; then
				app_helper="$(head -c 4096 -- "${app_dir}/helper_path" 2>/dev/null || true)"
			fi
			case "${app_helper}" in /*/gh_app_read_token.sh) ;; *) app_helper="" ;; esac
			if [[ "${app_helper}" =~ [[:cntrl:]] ]] || [ -L "${app_helper}" ]; then
				app_helper=""
			fi
		fi
		# Review of #12485: inside Actions a new token is fetched only when its
		# `::add-mask::` line can reach the runner (_GH_API_SAFE_APP_MASK_FD).
		if [ -f "${app_helper}" ] && [ -r "${app_helper}" ] \
			&& { [ "${GITHUB_ACTIONS:-false}" != "true" ] || [[ "${_GH_API_SAFE_APP_MASK_FD:-}" =~ ^[0-9]+$ ]]; } \
			&& app_log="$(umask 077; mktemp "${TMPDIR:-/tmp}/gh_api_safe_app_refresh.XXXXXX" 2>/dev/null)"; then
			GH_APP_READ_ENABLED=true GH_APP_READ_TOKEN_DIR="${app_dir}" bash "${app_helper}" refresh >"${app_log}" 2>&1 </dev/null || true
			if [ "${GITHUB_ACTIONS:-false}" = "true" ] && [[ "${_GH_API_SAFE_APP_MASK_FD:-}" =~ ^[0-9]+$ ]]; then
				# The mask line goes to the step's own stderr copy (before the
				# log line), never to stderr, so the refreshed token is masked.
				{ grep -a '^::add-mask::' "${app_log}" >&"${_GH_API_SAFE_APP_MASK_FD}"; } 2>/dev/null || true
			fi
			grep -a '^GH_APP_READ_TOKEN ' "${app_log}" >&2 2>/dev/null || true
			rm -f -- "${app_log}" 2>/dev/null || true
		elif [ -f "${app_helper}" ] && [ "${GITHUB_ACTIONS:-false}" = "true" ] \
			&& ! [[ "${_GH_API_SAFE_APP_MASK_FD:-}" =~ ^[0-9]+$ ]] \
			&& [ ! -e "${app_refused%/*}/gh_read_app_refresh_skipped_${app_run_key}" ] \
			&& ( set -C; : > "${app_refused%/*}/gh_read_app_refresh_skipped_${app_run_key}" ) 2>/dev/null; then
			# The skip (no mask fd inside Actions) is logged once per job with
			# the marker gh_read uses; the line holds no token.
			echo "GH_APP_READ_TOKEN op=refresh outcome=skipped reason=no_mask_fd" >&2
		elif { [ -z "${app_helper}" ] || [ ! -f "${app_helper}" ] || [ ! -r "${app_helper}" ]; } \
			&& [ ! -e "${app_refused%/*}/gh_read_app_refresh_helper_missing_${app_run_key}" ] \
			&& ( set -C; : > "${app_refused%/*}/gh_read_app_refresh_helper_missing_${app_run_key}" ) 2>/dev/null; then
			# No helper to refresh with: logged once per job with the marker
			# gh_read uses; the line holds no token.
			echo "GH_APP_READ_TOKEN op=refresh outcome=skipped reason=helper_missing" >&2
		fi
	fi
	if [ ! -f "${app_dir}/token" ] || [ -L "${app_dir}/token" ] || [ ! -s "${app_dir}/token" ]; then
		return 10
	fi
	app_now="$(date +%s)"
	app_expires="$(head -c 32 -- "${app_dir}/expires_epoch" 2>/dev/null || true)"
	if ! [[ "${app_expires}" =~ ^[0-9]{1,15}$ ]] || [ $(( 10#${app_expires} )) -le "${app_now}" ]; then
		return 10
	fi
	local app_xtrace=0 app_tok="" app_out="" app_err="" app_rc=0 app_reason="" app_reset="" app_headers=""
	case "$-" in
		*x*) app_xtrace=1 ;;
	esac
	{ set +x; } 2>/dev/null
	IFS= read -r -d '' app_tok < "${app_dir}/token" || true
	if [ -z "${app_tok}" ] || ! app_out="$(mktemp)"; then
		unset app_tok
		[ "${app_xtrace}" = "0" ] || set -x
		return 10
	fi
	if ! app_err="$(mktemp)"; then
		unset app_tok
		rm -f -- "${app_out}"
		[ "${app_xtrace}" = "0" ] || set -x
		return 10
	fi
	GH_CALL_COUNTER_TOKEN_KIND=other GH_TOKEN="${app_tok}" GITHUB_TOKEN="${app_tok}" gh api "$@" >"${app_out}" 2>"${app_err}" || app_rc=$?
	if [ "${app_rc}" -eq 0 ]; then
		unset app_tok
		[ "${app_xtrace}" = "0" ] || set -x
		cat "${app_out}"
		rm -f -- "${app_out}" "${app_err}"
		return 0
	fi
	if grep -qiE 'rate limit|abuse detection|secondary rate|HTTP 429' "${app_err}" 2>/dev/null; then
		app_reason="rate_limit"
		app_now="$(date +%s)"
		if grep -qiE 'secondary rate|abuse detection|HTTP 429' "${app_err}" 2>/dev/null; then
			app_reset=$(( app_now + 60 ))
		else
			# §14: one header probe with the App token is the only reset source
			# for this token (the PAT budget reads describe another token); a
			# refused call uses up nothing, and the latch stops further probes.
			if command -v timeout >/dev/null 2>&1; then
				app_headers="$(GH_CALL_COUNTER_TOKEN_KIND=other GH_TOKEN="${app_tok}" GITHUB_TOKEN="${app_tok}" timeout 30 gh api -i "repos/${GITHUB_REPOSITORY}" 2>/dev/null || true)"
			else
				app_headers="$(GH_CALL_COUNTER_TOKEN_KIND=other GH_TOKEN="${app_tok}" GITHUB_TOKEN="${app_tok}" gh api -i "repos/${GITHUB_REPOSITORY}" 2>/dev/null || true)"
			fi
			app_reset="$(printf '%s\n' "${app_headers}" | grep -i -m1 '^x-ratelimit-reset:' 2>/dev/null | tr -cd '0-9' || true)"
			if [[ "${app_reset}" =~ ^[0-9]{1,12}$ ]] && [ $(( 10#${app_reset} )) -gt "${app_now}" ] && [ $(( 10#${app_reset} )) -le $(( app_now + 3600 )) ]; then
				app_reset=$(( 10#${app_reset} ))
			else
				app_reset=$(( app_now + 300 ))
			fi
		fi
		if printf '%s' "${app_reset}" > "${app_limited}.tmp.$$" 2>/dev/null; then
			mv -f -- "${app_limited}.tmp.$$" "${app_limited}" 2>/dev/null || rm -f -- "${app_limited}.tmp.$$" 2>/dev/null || true
		else
			rm -f -- "${app_limited}.tmp.$$" 2>/dev/null || true
		fi
	elif grep -q 'HTTP 401' "${app_err}" 2>/dev/null; then
		app_reason="401"
	elif grep -q 'HTTP 403' "${app_err}" 2>/dev/null; then
		app_reason="403"
	elif grep -q 'HTTP 404' "${app_err}" 2>/dev/null; then
		app_reason="404"
	else
		app_reason="error"
	fi
	unset app_tok app_headers
	[ "${app_xtrace}" = "0" ] || set -x
	rm -f -- "${app_out}" "${app_err}"
	if [ "${app_reason}" = "401" ] || [ "${app_reason}" = "403" ]; then
		: > "${app_refused}" 2>/dev/null || true
	fi
	local app_caller="" app_caller_idx=1
	while [ "${app_caller_idx}" -lt "${#BASH_SOURCE[@]}" ]; do
		app_caller="$(basename -- "${BASH_SOURCE[${app_caller_idx}]:-}" 2>/dev/null || true)"
		if [ -n "${app_caller}" ] && [ "${app_caller}" != "comprehensive_test_and_release_gh_api.sh" ]; then
			break
		fi
		app_caller=""
		app_caller_idx=$((app_caller_idx + 1))
	done
	app_caller="${app_caller//[^A-Za-z0-9_.-]/}"
	echo "GH_READ_FALLBACK reason=${app_reason} caller=${app_caller:-unknown} token=app" >&2
	return 10
}

# gh_api_safe_quiet_print_read ARGS...
#
# gh_api_safe_quiet_print for a polling read: tries the job token first
# (GH_API_SAFE_USE_READ_TOKEN=1, issue #9888), then the PAT as before.
gh_api_safe_quiet_print_read()
{
	GH_API_SAFE_USE_READ_TOKEN=1 gh_api_safe_quiet_print "$@"
}

list_dispatch_runs()
{
	gh_api_safe "repos/${GITHUB_REPOSITORY}/actions/workflows/${WORKFLOW_FILE}/runs?event=workflow_dispatch&per_page=100"
}

# find_latest_scoped_run_field REPO CREATED_AFTER NAME_RE TITLE FIELD [MAX_PAGES]
#
# Prints FIELD of the newest workflow run in REPO created after
# CREATED_AFTER whose name matches NAME_RE (case-insensitive), whose
# conclusion is not `skipped`, and, when TITLE is non-empty, whose
# display_title equals TITLE. Prints nothing when no run matches.
#
# The runs endpoint lists every workflow of the repo newest first, and the
# release window alone can create more than 100 runs: release run
# 36374918973 saw 166 runs between the smoke issue and the Plan capture,
# with the real Plan run just past position 100 behind two `skipped` Plan
# runs for the same issue, so a single page missed it and deep verify failed.
# Pages are therefore read in order until one holds a match or comes back
# short (the last page).
#
# API calls: one REST read per 100 runs, newest first, at most MAX_PAGES
# reads (default FIND_LATEST_SCOPED_RUN_MAX_PAGES, 5; the release smoke
# test's run-ID captures pass 10, GitHub's 1,000-result ceiling for this
# list). A page with a match ends the scan, so the usual cost is one read.
# Failure: returns 1 when a page cannot be read, or is not a runs listing,
# and nothing matched yet (callers already fall back with `|| echo ""`).
# When MAX_PAGES is given, returns 2 when every page up to it was full and
# none matched, so the caller need not retry a walk that would repeat the
# same reads (PR #4730 review). Returns 0 otherwise.
FIND_LATEST_SCOPED_RUN_MAX_PAGES=5

find_latest_scoped_run_field()
{
	local repo="$1"
	local created_after="$2"
	local name_re="$3"
	local title="$4"
	local field="$5"
	local max_pages="${6:-${FIND_LATEST_SCOPED_RUN_MAX_PAGES}}"
	local page=1
	local runs_json=""
	local match=""
	local page_count=0

	while [ "${page}" -le "${max_pages}" ]; do
		if ! runs_json="$(gh_api_safe_print "repos/${repo}/actions/runs?per_page=100&page=${page}&created=>${created_after}")"; then
			return 1
		fi
		# A page that is not a runs listing would otherwise end the scan as a
		# short page (PR #4730 conformance audit).
		if ! printf '%s' "${runs_json}" | jq -e '.workflow_runs | type == "array"' >/dev/null 2>&1; then
			return 1
		fi
		match="$(printf '%s' "${runs_json}" | jq -r \
			--arg name_re "${name_re}" \
			--arg title "${title}" \
			--arg field "${field}" \
			'[.workflow_runs[]
				| select(.name | test($name_re; "i"))
				| select(.conclusion != "skipped")
				| select($title == "" or .display_title == $title)]
				| sort_by(.created_at)
				| last
				| .[$field] // empty' 2>/dev/null || echo "")"
		if [ -n "${match}" ] && [ "${match}" != "null" ]; then
			printf '%s' "${match}"
			return 0
		fi
		page_count="$(printf '%s' "${runs_json}" | jq -r '.workflow_runs | length' 2>/dev/null || echo 0)"
		if ! [[ "${page_count}" =~ ^[0-9]+$ ]] || [ "${page_count}" -lt 100 ]; then
			return 0
		fi
		page=$((page + 1))
	done
	if [ -n "${6:-}" ]; then
		return 2
	fi
	return 0
}

# --- Runner-wait-aware phase budgets (issue #10924) ---
#
# The e2e wait steps of the release gate (Phase 1 clarify, Phase 2 plan,
# Phase 3b implement, Phase 6 orchestrate-poll) end on an inactivity limit.
# Time their watched run spends waiting for a hosted runner is not
# inactivity: e2e_runner_wait_probe confirms that wait and the caller then
# resets its inactivity timer, up to a per-phase cap and a job-level
# ceiling. A started run gets its normal inactivity budget. Reaching the job
# ceiling only stops the extension: the reserve behind it covers the phase's
# own budget, so the phase then falls back to its normal inactivity limit and
# never ends earlier than before the extension existed. On the cap the
# caller runs e2e_runner_wait_finish and exits 0; the step after it, named
# with the RUNNER_WAIT_ONLY: marker, fails the job, so the gate's runner-wait
# stop (scripts/dispatch_and_watch_workflow_run.sh) does not count that job
# as a real failure. Sourcing this file still only defines functions and
# state. Log line (stable prefix):
#   E2E_RUNNER_WAIT phase=<p> run=<id> outcome=waiting|started|ceiling|cap total_wait_secs=<n> ...
E2E_RW_PHASE=""
E2E_RW_CAP_SECS=0
E2E_RW_CEILING=0
E2E_RW_TOTAL_SECS=0
E2E_RW_LAST_PROBE_AT=0
E2E_RW_LAST_WAITING_AT=0
E2E_RW_RUN_ID=""
E2E_RW_LIMIT=""
E2E_RW_CEILING_HIT=0

# e2e_runner_wait_init <phase> <cap_minutes> <reserve_minutes>
#
# phase: clarify|plan|implement|review|orchestrate. cap_minutes: not a
# number gives 60, above 180 is clamped to 180, 0 turns the extension off.
# The ceiling is E2E_JOB_STARTED_EPOCH + (E2E_JOB_TIMEOUT_MINUTES -
# reserve_minutes) * 60, the reserve covering this phase's own budget and
# every later phase; a missing or non-numeric input gives ceiling 0, and
# nothing is extended (the old inactivity rules apply).
e2e_runner_wait_init()
{
	local rw_init_phase="${1:-}" rw_init_cap="${2:-}" rw_init_reserve="${3:-}"
	case "${rw_init_phase}" in
		clarify|plan|implement|review|orchestrate) ;;
		*) rw_init_phase="unknown" ;;
	esac
	E2E_RW_PHASE="${rw_init_phase}"
	[[ "${rw_init_cap}" =~ ^[0-9]{1,6}$ ]] || rw_init_cap=60
	rw_init_cap=$((10#${rw_init_cap}))
	[ "${rw_init_cap}" -le 180 ] || rw_init_cap=180
	E2E_RW_CAP_SECS=$((rw_init_cap * 60))
	E2E_RW_CEILING=0
	if [[ "${E2E_JOB_STARTED_EPOCH:-}" =~ ^[0-9]{1,12}$ ]] && [[ "${E2E_JOB_TIMEOUT_MINUTES:-}" =~ ^[0-9]{1,6}$ ]] \
		&& [[ "${rw_init_reserve}" =~ ^[0-9]{1,6}$ ]]; then
		E2E_RW_CEILING=$(( 10#${E2E_JOB_STARTED_EPOCH} + (10#${E2E_JOB_TIMEOUT_MINUTES} - 10#${rw_init_reserve}) * 60 ))
		[ "${E2E_RW_CEILING}" -gt 0 ] || E2E_RW_CEILING=0
	fi
	E2E_RW_TOTAL_SECS=0
	E2E_RW_LAST_PROBE_AT=0
	E2E_RW_LAST_WAITING_AT=0
	E2E_RW_RUN_ID=""
	E2E_RW_LIMIT=""
	E2E_RW_CEILING_HIT=0
	return 0
}

# e2e_runner_wait_probe_due <now>: 0 when the extension is on and the last
# probe is at least 60 s old, so a caller can skip its own run-ID lookup.
e2e_runner_wait_probe_due()
{
	local rw_due_now="${1:-}"
	[[ "${rw_due_now}" =~ ^[0-9]+$ ]] || return 1
	[ "${E2E_RW_CAP_SECS:-0}" -gt 0 ] && [ "${E2E_RW_CEILING:-0}" -gt 0 ] || return 1
	[ "${E2E_RW_CEILING_HIT:-0}" = "0" ] || return 1
	[ $(( rw_due_now - ${E2E_RW_LAST_PROBE_AT:-0} )) -ge 60 ]
}

# e2e_runner_wait_probe <now> <run_id>
#
# Classifies the watched run (TEST_REPO) the way the Phase 4 review wait
# does: waiting when the run status is queued, or when it is in_progress
# with no job in progress and at least one job queued without a runner;
# a job waiting/pending without a runner (an environment or concurrency
# hold) is never a runner wait. Only the time between two consecutive
# waiting probes of the same run adds to E2E_RW_TOTAL_SECS.
# Returns 0 on a confirmed runner-wait poll (the caller resets its
# inactivity timer), 3 when still waiting and the total reached the cap
# (E2E_RW_LIMIT=cap), and 1 otherwise, including a failed read (fail open:
# the old inactivity rules apply). When still waiting and now +
# POLL_INTERVAL reached the job ceiling it logs outcome=ceiling once, stops
# probing (E2E_RW_CEILING_HIT=1) and returns 1: the phase keeps its normal
# inactivity budget from its last reset, which the reserve covers. API
# calls: at most one probe per 60 s, each 1 run read plus, for an
# in_progress run, 1 jobs?per_page=100 read.
e2e_runner_wait_probe()
{
	local rw_now="${1:-}" rw_run="${2:-}" rw_run_json="" rw_status="" rw_jobs_json="" rw_kind="" rw_margin="${POLL_INTERVAL:-0}"
	[ "${E2E_RW_CAP_SECS:-0}" -gt 0 ] && [ "${E2E_RW_CEILING:-0}" -gt 0 ] || return 1
	[ "${E2E_RW_CEILING_HIT:-0}" = "0" ] || return 1
	[[ "${rw_now}" =~ ^[0-9]+$ ]] || return 1
	[[ "${rw_margin}" =~ ^[0-9]+$ ]] || rw_margin=0
	if [ $(( rw_now - ${E2E_RW_LAST_PROBE_AT:-0} )) -lt 60 ]; then
		return 1
	fi
	# A probe without a run ID still counts, so the caller's lookup is throttled too.
	E2E_RW_LAST_PROBE_AT="${rw_now}"
	# Issue #10924 review: a caller that saw real activity after the last
	# confirmed waiting probe moved its LAST_ACTIVITY past it (a confirmed
	# probe sets LAST_ACTIVITY to that probe's time), so the run did not wait
	# the whole span: close the stretch. This also covers callers that do not
	# clear E2E_RW_LAST_WAITING_AT themselves (the inline clarify wait loop).
	if [[ "${LAST_ACTIVITY:-}" =~ ^[0-9]+$ ]] && [ "${E2E_RW_LAST_WAITING_AT:-0}" -gt 0 ] \
		&& [ "${LAST_ACTIVITY}" -gt "${E2E_RW_LAST_WAITING_AT}" ]; then
		E2E_RW_LAST_WAITING_AT=0
	fi
	# Issue #10924 review: a probe that confirms nothing (no run ID, a failed
	# read, an empty status) closes the stretch too, so only time between two
	# confirmed waiting probes adds to E2E_RW_TOTAL_SECS.
	[[ "${rw_run}" =~ ^[0-9]+$ ]] || { E2E_RW_LAST_WAITING_AT=0; return 1; }
	if [ "${rw_run}" != "${E2E_RW_RUN_ID}" ]; then
		E2E_RW_RUN_ID="${rw_run}"
		E2E_RW_LAST_WAITING_AT=0
	fi
	rw_run_json="$(gh_api_safe_quiet_print "repos/${TEST_REPO}/actions/runs/${rw_run}")" || { E2E_RW_LAST_WAITING_AT=0; return 1; }
	rw_status="$(printf '%s' "${rw_run_json}" | jq -r --argjson id "${rw_run}" 'if type == "object" and .id == $id and (.status | type) == "string" then .status else empty end' 2>/dev/null || true)"
	case "${rw_status}" in
		queued) rw_kind="waiting" ;;
		in_progress)
			rw_jobs_json="$(gh_api_safe_quiet_print "repos/${TEST_REPO}/actions/runs/${rw_run}/jobs?per_page=100")" || { E2E_RW_LAST_WAITING_AT=0; return 1; }
			rw_kind="$(printf '%s' "${rw_jobs_json}" | jq -r 'if (.jobs | type) != "array" then "unknown"
				elif any(.jobs[]; ((.status // "") == "waiting" or (.status // "") == "pending") and ((.runner_name // "") == "")) then "held"
				elif ([.jobs[] | select(.status == "in_progress")] | length) == 0 and any(.jobs[]; (.status // "") == "queued" and ((.runner_name // "") == "")) then "waiting"
				else "started" end' 2>/dev/null || echo unknown)"
			;;
		"") E2E_RW_LAST_WAITING_AT=0; return 1 ;;
		*) rw_kind="started" ;;
	esac
	if [ "${rw_kind}" != "waiting" ]; then
		if [ "${E2E_RW_LAST_WAITING_AT:-0}" -gt 0 ] && [ "${rw_kind}" = "started" ]; then
			echo "E2E_RUNNER_WAIT phase=${E2E_RW_PHASE} run=${rw_run} outcome=started total_wait_secs=${E2E_RW_TOTAL_SECS}"
		fi
		# Issue #10924 review: any non-waiting probe (started, held, unknown)
		# closes the stretch, so a hold between two waiting probes never adds
		# to E2E_RW_TOTAL_SECS.
		E2E_RW_LAST_WAITING_AT=0
		return 1
	fi
	if [ "${E2E_RW_LAST_WAITING_AT:-0}" -gt 0 ] && [ "${rw_now}" -ge "${E2E_RW_LAST_WAITING_AT}" ]; then
		E2E_RW_TOTAL_SECS=$(( E2E_RW_TOTAL_SECS + rw_now - E2E_RW_LAST_WAITING_AT ))
	else
		echo "E2E_RUNNER_WAIT phase=${E2E_RW_PHASE} run=${rw_run} outcome=waiting total_wait_secs=${E2E_RW_TOTAL_SECS}"
	fi
	E2E_RW_LAST_WAITING_AT="${rw_now}"
	if [ "${E2E_RW_TOTAL_SECS}" -ge "${E2E_RW_CAP_SECS}" ]; then
		E2E_RW_LIMIT="cap"
		return 3
	fi
	if [ $(( rw_now + rw_margin )) -ge "${E2E_RW_CEILING}" ]; then
		# Issue #10924 review: the ceiling never ends a phase early. It stops
		# the extension; the old inactivity limit runs from the last reset.
		E2E_RW_CEILING_HIT=1
		echo "E2E_RUNNER_WAIT phase=${E2E_RW_PHASE} run=${rw_run} outcome=ceiling total_wait_secs=${E2E_RW_TOTAL_SECS} ceiling=${E2E_RW_CEILING}"
		return 1
	fi
	return 0
}

# e2e_runner_wait_finish <phase> <run_id> <reason>
#
# Ends a phase on its runner-wait cap: logs the E2E_RUNNER_WAIT outcome=cap
# line and a runner-wait ::error::, writes status=timeout, runner_wait=true
# and runner_wait_secs=<n> to GITHUB_OUTPUT, and with
# DISPATCH_WATCH_STOP_RELEASE_GATE=true asks the gate to stop itself
# (E2E_RUNNER_WAIT_STOP_HELPER, default the watcher script). The caller
# exits 0 next; the RUNNER_WAIT_ONLY: marker step after it fails the job.
e2e_runner_wait_finish()
{
	local rw_fin_phase="${1:-${E2E_RW_PHASE:-unknown}}" rw_fin_run="${2:-}" rw_fin_reason="${3:-runner_wait_cap}" rw_fin_limit="${E2E_RW_LIMIT:-cap}"
	rw_fin_phase="$(printf '%s' "${rw_fin_phase}" | tr -cd 'a-z_-' | cut -c1-20)"
	rw_fin_reason="$(printf '%s' "${rw_fin_reason}" | tr -cd 'a-z_' | cut -c1-40)"
	[[ "${rw_fin_run}" =~ ^[0-9]+$ ]] || rw_fin_run="none"
	case "${rw_fin_limit}" in cap|job_ceiling) ;; *) rw_fin_limit="cap" ;; esac
	echo "E2E_RUNNER_WAIT phase=${rw_fin_phase:-unknown} run=${rw_fin_run} outcome=cap total_wait_secs=${E2E_RW_TOTAL_SECS:-0} cap_secs=${E2E_RW_CAP_SECS:-0} limit=${rw_fin_limit}"
	echo "::error::${rw_fin_phase^} run ${rw_fin_run} waited $(( ${E2E_RW_TOTAL_SECS:-0} / 60 )) minutes for a runner (${rw_fin_limit}); runner wait, not a ${rw_fin_phase} failure"
	if [ -n "${GITHUB_OUTPUT:-}" ]; then
		{
			echo "status=timeout"
			echo "runner_wait=true"
			echo "runner_wait_secs=${E2E_RW_TOTAL_SECS:-0}"
		} >> "${GITHUB_OUTPUT}"
	fi
	if [ "$(printf '%s' "${DISPATCH_WATCH_STOP_RELEASE_GATE:-false}" | tr '[:upper:]' '[:lower:]')" = "true" ] && [ "${rw_fin_run}" != "none" ]; then
		bash "${E2E_RUNNER_WAIT_STOP_HELPER:-./scripts/dispatch_and_watch_workflow_run.sh}" --stop-release-gate \
			--repo "${TEST_REPO}" --watched-run-id "${rw_fin_run}" --display-name "${rw_fin_phase}" \
			--runner-wait-reason "${rw_fin_reason:-runner_wait_cap}" || true
	fi
	return 0
}
