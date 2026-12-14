#!/usr/bin/env bash
# claude_pool_token.sh — fetch the Claude account pool for one Actions job.
#
# Run by .github/actions/claude-pool-token (plan "Token broker", Phase 4):
#   1. read broker_url / oidc_audience / probe_model / gate_utilization from
#      .github/ai/claude_engine.json;
#   2. request the job's GitHub OIDC token for that audience (the job needs
#      `permissions: id-token: write`);
#   3. POST it to the broker; mask every returned token the moment it is
#      parsed (spike S3: whitespace stripped first);
#   4. run the Haiku probe per account (spike S8) in an empty directory and
#      read the five_hour / seven_day utilisation (S7); up to
#      CLAUDE_POOL_PROBE_PARALLEL probes run at once, and the records are
#      parsed and logged in broker order once every probe has finished;
#   5. write the accounts under the gate, the one whose spare 7-day quota
#      expires soonest first (ties to the
#      alphabetically first name), to $CLAUDE_ENGINE_POOL_DIR
#      (default $RUNNER_TEMP/claude-pool): `order`, `tokens/<NAME>` (0600)
#      and `token` (the first account), which scripts/ai_engine.sh reads;
#   6. capacity tiers (claude-pool-capacity-tiers plan, Phase 1): read
#      `tier_gates` (`claude_engine.py tier-gates`) and run `choose` again
#      over the same probes for the standard and utility gates (no extra
#      probes). Each tier gets `order.<tier>` (0600; empty when its `choose`
#      is not `selected`) and `${CLAUDE_POOL_REASON_FILE}.<tier>` with its
#      outcome. The core list stays `order` with `gate_utilization`. With
#      CLAUDE_POOL_PROBE=false every list is the broker order.
#
# Outputs (GITHUB_OUTPUT): available=true|false, reason, accounts, pool_dir.
# Any failure is available=false with a reason and exit 0, so the job runs
# codex (plan D1). Logs carry the CLAUDE_POOL prefix and never a token. The
# OIDC token and the pool tokens never reach argv: curl reads its headers
# from a 0600 file and the CLI reads CLAUDE_CODE_OAUTH_TOKEN from the
# environment of its own subshell.
#
# Inputs (environment):
#   CLAUDE_ENGINE_CONFIG     engine config (default: next to this script)
#   CLAUDE_ENGINE_POOL_DIR   pool directory (default $RUNNER_TEMP/claude-pool)
#   CLAUDE_POOL_PROBE        `false` skips the probes (order = broker order)
#   CLAUDE_POOL_PROBE_TIMEOUT_SECS   per-probe limit (default 120)
#   CLAUDE_POOL_PROBE_PARALLEL       probes run at once (default 4; 1-16; any
#                            other value is 4 with a `CLAUDE_POOL
#                            probe_parallel_invalid fallback=4` line; 1 is the
#                            serial probe (spike S8) and the rollback). With more
#                            than 1, each probe gets its own 0700 HOME and
#                            CLAUDE_CONFIG_DIR under the pool's work directory.
#   CLAUDE_POOL_REASON_FILE  the outcome token for ai_engine.sh
#                            (default $RUNNER_TEMP/claude-pool-reason); the
#                            tier outcomes go to <file>.standard and
#                            <file>.utility
#   CLAUDE_POOL_OIDC_RETRY_ENABLED   bounded retry of the OIDC token request
#                            (default on; unset, empty or `true` in any case
#                            is on, `false` is off, any other value is off
#                            with a warning) (#8481)
#   CLAUDE_POOL_BROKER_RETRY_ENABLED bounded retry of the pool broker POST on
#                            000 / 429 / 5xx (default on; unset, empty or
#                            `true` in any case is on, `false` is off, any
#                            other value is off with a warning) (#10527)
#   CLAUDE_POOL_OIDC_RETRY_SLEEPS    the two sleeps between OIDC attempts (and
#                            between broker attempts), in
#                            seconds (default '2 5'; each 0-60)
#   ACTIONS_ID_TOKEN_REQUEST_URL / ACTIONS_ID_TOKEN_REQUEST_TOKEN (runner)
set -uo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
config="${CLAUDE_ENGINE_CONFIG:-${script_dir}/../.github/ai/claude_engine.json}"
pool_dir="${CLAUDE_ENGINE_POOL_DIR:-${RUNNER_TEMP:-/tmp}/claude-pool}"
probe_enabled="${CLAUDE_POOL_PROBE:-true}"
probe_timeout="${CLAUDE_POOL_PROBE_TIMEOUT_SECS:-120}"
[[ "${probe_timeout}" =~ ^[0-9]+$ ]] && [ "${probe_timeout}" -gt 0 ] || probe_timeout=120
output_file="${GITHUB_OUTPUT:-/dev/null}"
# The OIDC retry off switch and its sleeps (#8481). Neither raw value is ever
# echoed, so a value cannot inject a workflow command or leak into the log.
oidc_retry_raw="${CLAUDE_POOL_OIDC_RETRY_ENABLED:-}"
case "${oidc_retry_raw,,}" in
	""|true) oidc_retry_on=true ;;
	false) oidc_retry_on=false ;;
	*)
		oidc_retry_on=false
		echo "::warning::claude_pool_token.sh: CLAUDE_POOL_OIDC_RETRY_ENABLED is neither true nor false; OIDC retry off" >&2
		;;
esac
read -r -a oidc_retry_sleeps <<< "${CLAUDE_POOL_OIDC_RETRY_SLEEPS:-2 5}" || true
if [ "${#oidc_retry_sleeps[@]}" -ne 2 ] \
	|| ! [[ "${oidc_retry_sleeps[0]}" =~ ^[0-9]{1,2}$ && "${oidc_retry_sleeps[1]}" =~ ^[0-9]{1,2}$ ]] \
	|| [ "$((10#${oidc_retry_sleeps[0]}))" -gt 60 ] || [ "$((10#${oidc_retry_sleeps[1]}))" -gt 60 ]; then
	echo "CLAUDE_POOL oidc_retry_sleeps_invalid fallback=2,5"
	oidc_retry_sleeps=(2 5)
fi
# The broker retry off switch (#10527); the raw value is never echoed.
broker_retry_raw="${CLAUDE_POOL_BROKER_RETRY_ENABLED:-}"
case "${broker_retry_raw,,}" in
	""|true) broker_retry_on=true ;;
	false) broker_retry_on=false ;;
	*)
		broker_retry_on=false
		echo "::warning::claude_pool_token.sh: CLAUDE_POOL_BROKER_RETRY_ENABLED is neither true nor false; broker retry off" >&2
		;;
esac
# The pool directory is removed on failure only under the runner's temp root.
case "${RUNNER_TEMP:-/tmp}:${pool_dir}" in
	/*:/*) ;;
	*) printf 'available=false\nreason=pool_dir_invalid\naccounts=0\npool_dir=%s\n' "${pool_dir}" >> "${output_file}"; exit 0 ;;
esac
case "${pool_dir}" in
	"${RUNNER_TEMP:-/tmp}"/claude-pool|"${RUNNER_TEMP:-/tmp}"/claude-pool-*) ;;
	*)
		echo "::error::claude_pool_token.sh: CLAUDE_ENGINE_POOL_DIR must be an absolute …/claude-pool directory" >&2
		printf 'available=false\nreason=pool_dir_invalid\naccounts=0\npool_dir=%s\n' "${pool_dir}" >> "${output_file}"
		exit 0
		;;
esac
case "${pool_dir}" in
	*/../*|*/./*|*/..|*/.|"${RUNNER_TEMP:-/tmp}"/claude-pool-*/*)
		printf 'available=false\nreason=pool_dir_invalid\naccounts=0\npool_dir=%s\n' "${pool_dir}" >> "${output_file}"
		exit 0 ;;
esac

# The pool step's outcome file for scripts/ai_engine.sh; the capacity tiers
# write <file>.standard and <file>.utility next to it.
pool_reason_file="${CLAUDE_POOL_REASON_FILE:-${RUNNER_TEMP:-/tmp}/claude-pool-reason}"
# Tiers whose reason file this run already wrote (finish writes the rest).
pool_tier_reasons_written=" "

engine_py()
{
	PYTHONDONTWRITEBYTECODE=1 python3 "${script_dir}/claude_engine.py" "$@"
}

# The probe records (account name, window utilizations, reset times, status,
# error; never a token) for the `probes` output, so orchestrate_poll.yml can
# raise the hourly near-cap alert (scripts/claude_pool_health_alert.sh) even
# when every account is gated and the pool directory is removed.
probes="[]"

finish()
{
	local available="$1" reason="$2" count="${3:-0}"
	echo "CLAUDE_POOL available=${available} reason=${reason} accounts=${count}"
	{
		echo "available=${available}"
		echo "reason=${reason}"
		echo "accounts=${count}"
		echo "pool_dir=${pool_dir}"
		echo "probes=${probes}"
	} >> "${output_file}"
	if [ "${available}" != "true" ] && [ ! -L "${pool_dir}" ]; then
		rm -rf -- "${pool_dir}"
	fi
	# The pool step's outcome for scripts/ai_engine.sh
	# (ai_engine_no_account_reason): `all_gated` is the capacity reason that
	# lets a role fall back to codex (plan item 3e, D1). Written on every
	# outcome so a stale value never survives; a failed write is ignored.
	local reason_file="${pool_reason_file}" tier
	(
		umask 077
		[ ! -L "${reason_file}" ] || rm -f -- "${reason_file}"
		printf '%s\n' "${reason}" > "${reason_file}"
	) 2>/dev/null || true
	# A tier this run did not reach gets the core outcome, so no stale tier
	# reason survives either. A failed pool overwrites every tier reason, also
	# one the tier loop already wrote, so all roles see the same failure.
	for tier in standard utility; do
		if [ "${available}" = "true" ] && [[ "${pool_tier_reasons_written}" == *" ${tier} "* ]]; then
			continue
		fi
		write_tier_reason "${tier}" "${reason}"
	done
	exit 0
}

write_tier_reason()
{
	local tier="$1" tier_reason="$2"
	case "${tier}" in standard|utility) ;; *) return 1 ;; esac
	# Returns 1 when the write fails and leaves the tier unmarked, so finish
	# retries it; finish's own calls stay best-effort.
	(
		umask 077
		[ ! -L "${pool_reason_file}.${tier}" ] || rm -f -- "${pool_reason_file}.${tier}"
		printf '%s\n' "${tier_reason}" > "${pool_reason_file}.${tier}"
	) 2>/dev/null || return 1
	pool_tier_reasons_written="${pool_tier_reasons_written}${tier} "
}

# write_tier_files <tier> <reason> [names...]: `order.<tier>` (empty without
# names) and the tier's reason file. A failed list write removes the list and
# returns 1; the caller then fails the whole pool (pool_write_failed), since a
# missing list would make ai_engine.sh read the wider core `order`.
write_tier_files()
{
	local tier="$1" tier_reason="$2" tier_order
	shift 2
	case "${tier}" in standard|utility) ;; *) return 1 ;; esac
	tier_order="${pool_dir}/order.${tier}"
	if ! (
		umask 077
		[ ! -L "${tier_order}" ] || rm -f -- "${tier_order}"
		# No set -e here: each write fails the subshell itself, not chmod.
		if [ "$#" -gt 0 ]; then
			printf '%s\n' "$@" > "${tier_order}" || exit 1
		else
			: > "${tier_order}" || exit 1
		fi
		chmod 0600 "${tier_order}"
	) 2>/dev/null; then
		rm -f -- "${tier_order}"
		echo "CLAUDE_POOL tier=${tier} write_failed=true"
		return 1
	fi
	# A missing tier reason would make ai_engine.sh read the core reason
	# (`selected` -> no_credential, exit 76) for an empty tier list.
	if ! write_tier_reason "${tier}" "${tier_reason}"; then
		echo "CLAUDE_POOL tier=${tier} write_failed=true"
		return 1
	fi
}

[ ! -L "${pool_dir}" ] || finish false pool_dir_invalid
[ -f "${config}" ] || finish false config_missing
broker_url="$(engine_py config --config "${config}" --key broker_url 2>/dev/null)" || finish false config_invalid
[ -z "${broker_url}" ] || [[ "${broker_url}" =~ ^https://claude-pool-broker\.shubhodeep\.workers\.dev/v1/pool$|^http://(127\.0\.0\.1|localhost)(:[0-9]{1,5})?/v1/pool$ ]] || finish false broker_url_invalid
[ "${GITHUB_ACTIONS:-false}" != true ] || [ -z "${broker_url}" ] || [[ "${broker_url}" == "https://claude-pool-broker.shubhodeep.workers.dev/v1/pool" ]] || finish false broker_url_invalid
audience="$(engine_py config --config "${config}" --key oidc_audience 2>/dev/null)" || finish false config_invalid
probe_model="$(engine_py config --config "${config}" --key probe_model 2>/dev/null)" || finish false config_invalid
gate="$(engine_py config --config "${config}" --key gate_utilization 2>/dev/null)" || finish false config_invalid
# The standard and utility gates (core is gate_utilization). An unreadable
# or malformed answer uses the core gate for both, today's behaviour.
gate_standard="${gate}"
gate_utility="${gate}"
# Its stderr (an ignored invalid tier_gates value) stays in the job log.
tier_gates_line="$(engine_py tier-gates --config "${config}")" || tier_gates_line=""
tier_gate_re='(0?\.[0-9]+|1(\.0+)?)'
if [[ "${tier_gates_line}" =~ ^core=${tier_gate_re}\ standard=${tier_gate_re}\ utility=${tier_gate_re}$ ]]; then
	gate_standard="${BASH_REMATCH[3]}"
	gate_utility="${BASH_REMATCH[5]}"
else
	echo "CLAUDE_POOL tier_gates_unavailable fallback=core"
fi
[ -n "${broker_url}" ] || finish false broker_not_configured
if [ -z "${ACTIONS_ID_TOKEN_REQUEST_URL:-}" ] || [ -z "${ACTIONS_ID_TOKEN_REQUEST_TOKEN:-}" ]; then
	finish false oidc_unavailable
fi
command -v curl >/dev/null 2>&1 || finish false curl_missing

rm -rf -- "${pool_dir}"
mkdir -p "${pool_dir}/tokens" "${pool_dir}/work" || finish false pool_dir_failed
chmod 0700 "${pool_dir}" "${pool_dir}/tokens" "${pool_dir}/work"
work="${pool_dir}/work"
umask 077

# 2. The OIDC token (ACTIONS_ID_TOKEN_REQUEST_TOKEN authenticates the request).
printf 'Authorization: bearer %s\n' "${ACTIONS_ID_TOKEN_REQUEST_TOKEN}" > "${work}/oidc-request-headers"
# Bounded retry (#8481): at most 3 attempts, only on 000 (no response), 429 or
# 5xx; 401, 403 and every other code fail at once. The header file is kept
# until the loop ends. Each retry line carries only the attempt number (the
# attempt about to be made, 2 or 3) and the 3-digit code, never the URL.
oidc_max_attempts=1
[ "${oidc_retry_on}" != "true" ] || oidc_max_attempts=3
oidc_attempt=1
while :; do
	oidc_code="$(curl -sS -o "${work}/oidc.json" -w '%{http_code}' --max-time 30 \
		-H @"${work}/oidc-request-headers" \
		"${ACTIONS_ID_TOKEN_REQUEST_URL}$([[ "${ACTIONS_ID_TOKEN_REQUEST_URL}" == *\?* ]] && printf '&' || printf '?')audience=${audience}" 2>/dev/null)" || oidc_code="000"
	[ "${oidc_code}" != "200" ] || break
	[ "${oidc_attempt}" -lt "${oidc_max_attempts}" ] || break
	[[ "${oidc_code}" =~ ^(000|429|5[0-9][0-9])$ ]] || break
	echo "CLAUDE_POOL oidc_retry attempt=$((oidc_attempt + 1)) code=${oidc_code}"
	sleep "$((10#${oidc_retry_sleeps[oidc_attempt - 1]}))"
	oidc_attempt=$((oidc_attempt + 1))
done
rm -f -- "${work}/oidc-request-headers"
[ "${oidc_code}" = "200" ] || finish false "oidc_request_failed_${oidc_code}"
if ! python3 - "${work}/oidc.json" "${work}/broker-request-headers" <<'PY'
import json, re, sys
try:
	value = json.load(open(sys.argv[1], encoding="utf-8")).get("value")
except (OSError, ValueError, AttributeError):
	sys.exit(1)
if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{20,8192}", value):
	sys.exit(1)
print(f"::add-mask::{value}")
with open(sys.argv[2], "w", encoding="utf-8") as handle:
	handle.write(f"Authorization: Bearer {value}\n")
PY
then
	rm -f -- "${work}/oidc.json"
	finish false oidc_invalid
fi
rm -f -- "${work}/oidc.json"

# 3. The broker.
# Bounded retry (#10527): at most 3 attempts, only on 000 (no response), 429
# or 5xx; 403 and every other code fail at once. The header file holds the
# OIDC JWT, so it is kept until the loop ends. Retry lines carry only the
# attempt number, the 3-digit code and the guarded broker error token, never
# the URL.
broker_max_attempts=1
[ "${broker_retry_on}" != "true" ] || broker_max_attempts=3
broker_attempt=1
while :; do
	rm -f -- "${work}/broker.json"
	broker_code="$(curl -sS -o "${work}/broker.json" -w '%{http_code}' --max-time 30 -X POST \
		-H @"${work}/broker-request-headers" -H 'Content-Length: 0' \
		"${broker_url}" 2>/dev/null)"
	broker_curl_rc=$?
	# Keep a status curl already received even when it exits nonzero (a body
	# cut off after the headers), so a 403 is not retried as 000; only output
	# that is not a 3-digit HTTP code becomes 000.
	[[ "${broker_code}" =~ ^[1-5][0-9][0-9]$ ]] || broker_code="000"
	# A 200 whose transfer failed (curl exit 18/28/56: body cut off) is not a
	# usable answer: treat it as no response (000), so it is retried and never
	# parsed as the account list.
	[ "${broker_curl_rc}" -eq 0 ] || [ "${broker_code}" != "200" ] || broker_code="000"
	[ "${broker_code}" != "200" ] || break
	[ "${broker_attempt}" -lt "${broker_max_attempts}" ] || break
	[[ "${broker_code}" =~ ^(000|429|5[0-9][0-9])$ ]] || break
	# Keep the failed attempt's broker error token (same [a-z_]{1,40} guard as
	# below), so a 503 that clears on retry still says which 503 it was.
	broker_retry_error="$(python3 -c 'import json,re,sys; e=json.load(open(sys.argv[1])).get("error",""); print(e if re.fullmatch(r"[a-z_]{1,40}", e) else "")' "${work}/broker.json" 2>/dev/null || true)"
	echo "CLAUDE_POOL broker_retry attempt=$((broker_attempt + 1)) code=${broker_code} error=${broker_retry_error:-unknown}"
	sleep "$((10#${oidc_retry_sleeps[broker_attempt - 1]}))"
	broker_attempt=$((broker_attempt + 1))
done
rm -f -- "${work}/broker-request-headers"
if [ "${broker_code}" != "200" ]; then
	reason="$(python3 -c 'import json,re,sys; e=json.load(open(sys.argv[1])).get("error",""); print(e if re.fullmatch(r"[a-z_]{1,40}", e) else "")' "${work}/broker.json" 2>/dev/null || true)"
	rm -f -- "${work}/broker.json"
	case "${broker_code}" in
		403) finish false "broker_refused_${reason:-unknown}" ;;
		*)
			echo "CLAUDE_POOL broker_unavailable code=${broker_code} error=${reason:-unknown}"
			finish false "broker_unavailable_${broker_code}"
			;;
	esac
fi
# Mask first, then write one 0600 file per account; names were validated.
if ! python3 - "${work}/broker.json" "${pool_dir}" <<'PY'
import json, os, re, sys
try:
	body = json.load(open(sys.argv[1], encoding="utf-8"))
except (OSError, ValueError):
	sys.exit(1)
accounts = body.get("accounts") if isinstance(body, dict) else None
if not isinstance(accounts, list):
	sys.exit(1)
kept = []
for entry in accounts:
	if not isinstance(entry, dict):
		continue
	name, token = entry.get("name"), entry.get("token")
	if not isinstance(name, str) or not re.fullmatch(r"[A-Z0-9_]{1,64}", name) or name in kept:
		continue
	if not isinstance(token, str):
		continue
	token = re.sub(r"\s+", "", token)
	if not token:
		continue
	print(f"::add-mask::{token}", flush=True)
	path = os.path.join(sys.argv[2], "tokens", name)
	fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
	with os.fdopen(fd, "w", encoding="utf-8") as handle:
		handle.write(token)
	kept.append(name)
with open(os.path.join(sys.argv[2], "broker-order"), "w", encoding="utf-8") as handle:
	handle.write("".join(f"{name}\n" for name in kept))
PY
then
	rm -f -- "${work}/broker.json"
	finish false broker_response_invalid
fi
rm -f -- "${work}/broker.json"
mapfile -t accounts < "${pool_dir}/broker-order"
[ "${#accounts[@]}" -gt 0 ] || finish false no_accounts

write_order()
{
	[ "$#" -gt 0 ] && [ -f "${pool_dir}/tokens/$1" ] || return 1
	printf '%s\n' "$@" > "${pool_dir}/order" || return 1
	cp -- "${pool_dir}/tokens/$1" "${pool_dir}/token" || return 1
	chmod 0600 "${pool_dir}/order" "${pool_dir}/token"
}

if [ "${probe_enabled}" = "false" ]; then
	write_order "${accounts[@]}" || finish false pool_write_failed
	# No readings: every tier gets the broker order.
	write_tier_files standard probe_skipped "${accounts[@]}" || finish false pool_write_failed
	write_tier_files utility probe_skipped "${accounts[@]}" || finish false pool_write_failed
	finish true probe_skipped "${#accounts[@]}"
fi
command -v claude >/dev/null 2>&1 || finish false cli_missing

# 4. One Haiku probe per account, in an empty directory with no settings.
# Up to CLAUDE_POOL_PROBE_PARALLEL probes run at once (default 4, 1-16). The
# raw value is never echoed, so it cannot inject a workflow command. With 1
# the probes run one after another in today's environment (the rollback).
probe_parallel_raw="${CLAUDE_POOL_PROBE_PARALLEL:-4}"
if [[ "${probe_parallel_raw}" =~ ^[1-9][0-9]?$ ]] && [ "${probe_parallel_raw}" -le 16 ]; then
	probe_parallel="${probe_parallel_raw}"
else
	probe_parallel=4
	echo "CLAUDE_POOL probe_parallel_invalid fallback=4"
fi
# Concurrent CLIs must not share ~/.claude state, so with more than one probe
# at once each gets its own HOME and CLAUDE_CONFIG_DIR (0700) under ${work}.
probe_isolated_home=false
[ "${probe_parallel}" -le 1 ] || probe_isolated_home=true
mkdir -m 0700 "${work}/probe-cwd"

# One probe, run in its own background subshell. The token is read inside
# the subshell and reaches the CLI through its environment, never argv.
_claude_pool_probe_one()
{
	local name="$1"
	cd "${work}/probe-cwd" || exit 1
	unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN ANTHROPIC_BASE_URL ACTIONS_ID_TOKEN_REQUEST_TOKEN ACTIONS_ID_TOKEN_REQUEST_URL GH_TOKEN GITHUB_TOKEN
	# A token file that cannot be read fails the probe (probe_failed) at once.
	CLAUDE_CODE_OAUTH_TOKEN="$(cat -- "${pool_dir}/tokens/${name}")" || exit 1
	export CLAUDE_CODE_OAUTH_TOKEN
	export CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 DISABLE_AUTOUPDATER=1
	if [ "${probe_isolated_home}" = true ]; then
		export HOME="${work}/probe-home-${name}" CLAUDE_CONFIG_DIR="${work}/probe-home-${name}/.claude"
	fi
	timeout --kill-after=10s "${probe_timeout}s" claude -p --model "${probe_model}" \
		--output-format stream-json --verbose --strict-mcp-config --setting-sources "" \
		"Reply OK" < /dev/null > "${work}/probe-${name}.jsonl" 2> /dev/null
}

# Launch in broker order with at most probe_parallel running. `wait -n`
# returns when any job ends (or at once with none left), so the counter can
# over-count running jobs but never under-count them.
probe_running=0
for name in "${accounts[@]}"; do
	if [ "${probe_running}" -ge "${probe_parallel}" ]; then
		wait -n
		probe_running=$((probe_running - 1))
	fi
	rm -f -- "${work}/probe-${name}.jsonl" "${work}/probe-rc-${name}"
	if [ "${probe_isolated_home}" = true ]; then
		rm -rf -- "${work}/probe-home-${name}"
		if ! mkdir -m 0700 "${work}/probe-home-${name}" "${work}/probe-home-${name}/.claude"; then
			printf '1\n' > "${work}/probe-rc-${name}"
			continue
		fi
	fi
	(
		probe_one_rc=0
		( _claude_pool_probe_one "${name}" ) || probe_one_rc=$?
		printf '%s\n' "${probe_one_rc}" > "${work}/probe-rc-${name}"
	) &
	probe_running=$((probe_running + 1))
done
wait

# Parse and log in broker order, so `probes` and the log keep their order.
probes="["
separator=""
for name in "${accounts[@]}"; do
	transcript="${work}/probe-${name}.jsonl"
	probe_rc="$(cat -- "${work}/probe-rc-${name}" 2>/dev/null)"
	[[ "${probe_rc}" =~ ^[0-9]+$ ]] || probe_rc=1
	# A probe that ended before the CLI ran wrote no transcript; read nothing
	# instead of printing a redirect error (the record is still probe_failed).
	probe_input="${transcript}"
	[ -f "${probe_input}" ] || probe_input=/dev/null
	record="$(engine_py probe-parse --account "${name}" --exit-code "${probe_rc}" < "${probe_input}")" || record="{\"account\": \"${name}\", \"error\": \"probe_failed\"}"
	rm -f -- "${transcript}" "${work}/probe-rc-${name}"
	rm -rf -- "${work}/probe-home-${name}"
	echo "CLAUDE_POOL probe $(printf '%s' "${record}" | python3 -c 'import json,sys; r=json.load(sys.stdin); print(" ".join(f"{k}={r.get(k)}" for k in ("account","five_hour","seven_day","status","error")))')"
	probes="${probes}${separator}${record}"
	separator=","
done
probes="${probes}]"

# 5. The accounts under the gate, spare 7-day quota expiring soonest first.
verdict="$(printf '%s' "${probes}" | engine_py choose --gate "${gate}")" || finish false choose_failed
outcome="$(printf '%s' "${verdict}" | python3 -c 'import json,sys; print(json.load(sys.stdin)["outcome"])')"
if [ "${outcome}" != "selected" ]; then
	finish false "${outcome}"
fi
mapfile -t ordered < <(printf '%s' "${verdict}" | python3 -c 'import json,sys; print("\n".join(json.load(sys.stdin)["order"]))')
# 6. The capacity tiers: the same probes under the standard and utility
# gates. Each list is kept to names in the core list, so the token pruning
# below never removes a token a tier needs. `--known-only` leaves out an
# account without a usage reading: it was never shown to be under the lower
# gate (core keeps such accounts, as before). A tier whose gate equals the
# core gate skips `--known-only`, so its list is the core list and the
# rollback (all three gates at gate_utilization) restores the old lists.
for tier in standard utility; do
	tier_gate="${gate_standard}"
	[ "${tier}" != utility ] || tier_gate="${gate_utility}"
	tier_outcome="choose_failed"
	tier_names=()
	tier_choose_args=(choose --gate "${tier_gate}" --known-only)
	# 0 equal, 3 unequal; any other status (python3 missing, a crash or a
	# value that is not a number) keeps --known-only and is logged.
	tier_gate_cmp=0
	python3 -c 'import sys; sys.exit(0 if float(sys.argv[1]) == float(sys.argv[2]) else 3)' "${tier_gate}" "${gate}" 2>/dev/null || tier_gate_cmp=$?
	case "${tier_gate_cmp}" in
		0) tier_choose_args=(choose --gate "${tier_gate}") ;;
		3) ;;
		*) echo "CLAUDE_POOL tier=${tier} gate_compare_failed=true" ;;
	esac
	if tier_verdict="$(printf '%s' "${probes}" | engine_py "${tier_choose_args[@]}")"; then
		tier_outcome="$(printf '%s' "${tier_verdict}" | python3 -c 'import json,re,sys; o=json.load(sys.stdin)["outcome"]; print(o if re.fullmatch(r"[a-z_]{1,40}", o) else "choose_failed")' 2>/dev/null)" || tier_outcome="choose_failed"
		if [ "${tier_outcome}" = "selected" ]; then
			while IFS= read -r name; do
				case " ${ordered[*]} " in
					*" ${name} "*) tier_names+=("${name}") ;;
				esac
			done < <(printf '%s' "${tier_verdict}" | python3 -c 'import json,sys; print("\n".join(json.load(sys.stdin)["order"]))')
			[ "${#tier_names[@]}" -gt 0 ] || tier_outcome="all_gated"
		fi
	fi
	write_tier_files "${tier}" "${tier_outcome}" "${tier_names[@]}" || finish false pool_write_failed
	echo "CLAUDE_POOL tier=${tier} gate=${tier_gate} outcome=${tier_outcome} accounts=${#tier_names[@]}"
done
for name in "${accounts[@]}"; do
	case " ${ordered[*]} " in
		*" ${name} "*) ;;
		*) rm -f -- "${pool_dir}/tokens/${name}" ;;
	esac
done
write_order "${ordered[@]}" || finish false pool_write_failed
finish true selected "${#ordered[@]}"
