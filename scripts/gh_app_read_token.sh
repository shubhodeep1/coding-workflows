#!/usr/bin/env bash
{ set +x; } 2>/dev/null
# gh_app_read_token.sh — fetch the read-only GitHub App token for one job.
#
# Issue #12455, Refs #12405 (docs/plans/github-app-read-allowance-plan.md,
# Phase 1 step 4). The broker route is POST /v1/github-read-token in
# tools/claude-pool-broker/src/index.ts; its header comment holds the
# response contract this helper reads:
#   200 {"token", "expires_at", "repositories"}; any other status carries
#   {"error": "<code>"} and means "no App token".
#
# Subcommands (every form ALWAYS exits 0, so it never fails a job):
#   fetch [--scope own|fleet]  one OIDC request and one broker POST; writes the
#                              token and its expiry, exports the folder path.
#   refresh                    internal entry for gh_read (Phase 1 step 5):
#                              fetches a new token only when fewer than 300 s
#                              are left (or there is none) and the last
#                              attempt is at least 300 s old, under a lock, so
#                              parallel callers fetch once; once the job's two
#                              broker requests are used it is a no-op (an
#                              expired token is still dropped). Its no-op paths are
#                              silent. It prints `::add-mask::` to stdout, so a
#                              caller must not capture its stdout as data.
#   cleanup                    deletes the folder; safe to run twice.
#
# Inputs (environment; every default lives here):
#   GH_APP_READ_ENABLED        `true` (any case) turns fetch/refresh on;
#                              default `false` (no-op, one notice line).
#   GH_APP_READ_TOKEN_DIR      the folder (default $RUNNER_TEMP/gh-app-read);
#                              must sit under ${RUNNER_TEMP:-/tmp}.
#   GH_APP_READ_BROKER_TIMEOUT_SECS  curl --max-time for the OIDC request and
#                              the broker POST (default 5; 1-30, any other
#                              value is 5); --connect-timeout is min(3, it).
#   CLAUDE_ENGINE_CONFIG       engine config holding broker_url (default
#                              .github/ai/claude_engine.json next to this
#                              script); the route is the origin of
#                              broker_url plus /v1/github-read-token.
#   ACTIONS_ID_TOKEN_REQUEST_URL / ACTIONS_ID_TOKEN_REQUEST_TOKEN (runner;
#                              missing, e.g. on fork PRs, means a quiet skip).
#
# Folder contract (read by gh_read):
#   ${GH_APP_READ_TOKEN_DIR}/  0700
#     token            0600  the App token, no newline (format and length are
#                            not fixed; never assume either)
#     expires_at       0600  ISO-8601 string as the broker returned it
#     expires_epoch    0600  integer seconds
#     scope            0600  own | fleet
#     last_attempt     0600  epoch of the last broker attempt
#     broker_requests  0600  broker requests made by this job (2 at most,
#                            plan §15)
#     helper_path      0600  absolute path of this script as `fetch` ran it;
#                            gh_read's refresh runs it when no copy sits next
#                            to the sourced gh_helpers.sh (the staged runtime
#                            folders hold none)
#     lock / lock.d          refresh lock (flock, or mkdir when flock is absent)
#     work/            0700  short-lived header files and broker answer,
#                            removed on every finish
# Output (GITHUB_ENV): GH_APP_READ_TOKEN_DIR=<path> only, never the token.
#
# Log: exactly one line per fetch/cleanup run (refresh: only on its request
# path):
#   GH_APP_READ_TOKEN op=<fetch|refresh|cleanup|unknown>
#     outcome=<granted|skipped|refused|error|removed> reason=<code>
# The reason is a fixed code or a guarded broker error code. The token, the
# OIDC request token, the OIDC JWT and the response body are never logged and
# never reach argv: curl reads its headers from 0600 files.
set -uo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
gh_app_read_config="${CLAUDE_ENGINE_CONFIG:-${script_dir}/../.github/ai/claude_engine.json}"
gh_app_read_root="${RUNNER_TEMP:-/tmp}"
gh_app_read_dir="${GH_APP_READ_TOKEN_DIR:-${gh_app_read_root%/}/gh-app-read}"
gh_app_read_audience="coding-workflows-github-read"
gh_app_read_route_suffix="/v1/github-read-token"
gh_app_read_min_left_secs=300
gh_app_read_throttle_secs=300
gh_app_read_request_cap=2
gh_app_read_work=""
gh_app_read_lock_dir_held=""

gh_app_read_timeout="${GH_APP_READ_BROKER_TIMEOUT_SECS:-5}"
if ! [[ "${gh_app_read_timeout}" =~ ^[0-9]{1,2}$ ]] || [ "$((10#${gh_app_read_timeout}))" -lt 1 ] || [ "$((10#${gh_app_read_timeout}))" -gt 30 ]; then
	gh_app_read_timeout=5
fi
gh_app_read_timeout="$((10#${gh_app_read_timeout}))"
gh_app_read_connect_timeout=3
[ "${gh_app_read_timeout}" -ge 3 ] || gh_app_read_connect_timeout="${gh_app_read_timeout}"

umask 077

gh_app_read_enabled()
{
	local raw="${GH_APP_READ_ENABLED:-false}"
	[ "${raw,,}" = "true" ]
}

# finish <op> <outcome> <reason>: the one log line, then exit 0.
finish()
{
	local op="$1" outcome="$2" reason="$3"
	case "${op}" in fetch|refresh|cleanup|unknown) ;; *) op=unknown ;; esac
	case "${outcome}" in granted|skipped|refused|error|removed) ;; *) outcome=error ;; esac
	[[ "${reason}" =~ ^[a-z0-9_]{1,60}$ ]] || reason=unknown
	finish_quiet
	echo "GH_APP_READ_TOKEN op=${op} outcome=${outcome} reason=${reason}"
	exit 0
}

# finish_quiet: tidy up and exit 0 without a log line (refresh no-ops).
finish_quiet()
{
	if [ -n "${gh_app_read_work}" ] && [ -d "${gh_app_read_work}" ] && [ ! -L "${gh_app_read_work}" ]; then
		rm -rf -- "${gh_app_read_work}" 2>/dev/null || true
	fi
	if [ -n "${gh_app_read_lock_dir_held}" ]; then
		rmdir -- "${gh_app_read_lock_dir_held}" 2>/dev/null || true
		gh_app_read_lock_dir_held=""
	fi
	[ "${FUNCNAME[1]:-}" = "finish" ] || exit 0
}

# dir_path_ok: the folder path is absolute, under the runner temp root, and
# holds no `.`/`..` segment or control character (newline included).
dir_path_ok()
{
	local dir="${gh_app_read_dir}" root="${gh_app_read_root}"
	case "${root}" in /*) ;; *) return 1 ;; esac
	[[ "${dir}" =~ [[:cntrl:]] ]] && return 1
	[[ "${root}" =~ [[:cntrl:]] ]] && return 1
	case "${dir}" in
		"${root%/}"/?*) ;;
		*) return 1 ;;
	esac
	case "${dir}" in
		*/../*|*/./*|*/..|*/.|*//*) return 1 ;;
	esac
	return 0
}

# resolve_dir: dir_path_ok and not a symlink.
resolve_dir()
{
	dir_path_ok || return 1
	[ ! -L "${gh_app_read_dir}" ] || return 1
	return 0
}

read_int_file()
{
	local value=""
	[ -f "$1" ] && [ ! -L "$1" ] && value="$(head -c 32 -- "$1" 2>/dev/null)"
	[[ "${value}" =~ ^[0-9]{1,15}$ ]] || value=0
	printf '%s' "$((10#${value}))"
}

write_state()
{
	local name="$1" value="$2" tmp
	tmp="${gh_app_read_dir}/.${name}.tmp.$$"
	rm -f -- "${tmp}" 2>/dev/null
	printf '%s' "${value}" > "${tmp}" 2>/dev/null || { rm -f -- "${tmp}"; return 1; }
	chmod 0600 "${tmp}" 2>/dev/null
	mv -f -- "${tmp}" "${gh_app_read_dir}/${name}" 2>/dev/null || { rm -f -- "${tmp}"; return 1; }
}

engine_py()
{
	PYTHONDONTWRITEBYTECODE=1 python3 "${script_dir}/claude_engine.py" "$@"
}

# resolve_route <op>: sets gh_app_read_route or finishes with a reason. Same
# strict allow-check as scripts/claude_pool_token.sh.
resolve_route()
{
	local op="$1" broker_url
	[ -f "${gh_app_read_config}" ] || finish "${op}" error config_missing
	broker_url="$(engine_py config --config "${gh_app_read_config}" --key broker_url 2>/dev/null)" || finish "${op}" error config_invalid
	[ -n "${broker_url}" ] || finish "${op}" skipped broker_not_configured
	[[ "${broker_url}" =~ ^https://claude-pool-broker\.shubhodeep\.workers\.dev/v1/pool$|^http://(127\.0\.0\.1|localhost)(:[0-9]{1,5})?/v1/pool$ ]] || finish "${op}" error broker_url_invalid
	[ "${GITHUB_ACTIONS:-false}" != true ] || [[ "${broker_url}" == "https://claude-pool-broker.shubhodeep.workers.dev/v1/pool" ]] || finish "${op}" error broker_url_invalid
	gh_app_read_route="${broker_url%/v1/pool}${gh_app_read_route_suffix}"
}

# prune_expired_token: after a non-granted answer, keep an earlier token only
# while its expiry is still in the future.
prune_expired_token()
{
	local now expires
	now="$(date +%s)"
	expires="$(read_int_file "${gh_app_read_dir}/expires_epoch")"
	if [ "${expires}" -le "${now}" ]; then
		rm -f -- "${gh_app_read_dir}/token" "${gh_app_read_dir}/expires_at" "${gh_app_read_dir}/expires_epoch" 2>/dev/null || true
	fi
}

finish_failed()
{
	prune_expired_token
	finish "$@"
}

# request_token <op> <scope>: the shared core of fetch and refresh. One OIDC
# request and one broker POST, no retry.
request_token()
{
	local op="$1" scope="$2" count now oidc_code broker_code broker_curl_rc error_code sep
	count="$(read_int_file "${gh_app_read_dir}/broker_requests")"
	[ "${count}" -lt "${gh_app_read_request_cap}" ] || finish_failed "${op}" refused request_cap
	now="$(date +%s)"
	write_state last_attempt "${now}" || finish "${op}" error state_write_failed

	gh_app_read_work="${gh_app_read_dir}/work"
	if [ -L "${gh_app_read_work}" ]; then
		rm -f -- "${gh_app_read_work}"
	fi
	rm -rf -- "${gh_app_read_work}" 2>/dev/null
	mkdir -p -- "${gh_app_read_work}" 2>/dev/null || finish "${op}" error dir_failed
	chmod 0700 "${gh_app_read_work}" 2>/dev/null || finish "${op}" error dir_failed

	# The OIDC token; ACTIONS_ID_TOKEN_REQUEST_TOKEN goes through a 0600
	# header file (printf is a builtin, so it never reaches argv).
	printf 'Authorization: bearer %s\n' "${ACTIONS_ID_TOKEN_REQUEST_TOKEN}" > "${gh_app_read_work}/oidc-request-headers" || finish_failed "${op}" error dir_failed
	sep='?'
	[[ "${ACTIONS_ID_TOKEN_REQUEST_URL}" != *\?* ]] || sep='&'
	oidc_code="$(curl -sS -o "${gh_app_read_work}/oidc.json" -w '%{http_code}' \
		--max-time "${gh_app_read_timeout}" --connect-timeout "${gh_app_read_connect_timeout}" \
		-H @"${gh_app_read_work}/oidc-request-headers" \
		"${ACTIONS_ID_TOKEN_REQUEST_URL}${sep}audience=${gh_app_read_audience}" 2>/dev/null)" || oidc_code="000"
	rm -f -- "${gh_app_read_work}/oidc-request-headers"
	[[ "${oidc_code}" =~ ^[1-5][0-9][0-9]$ ]] || oidc_code="000"
	[ "${oidc_code}" = "200" ] || finish_failed "${op}" error "oidc_request_failed_${oidc_code}"
	if ! python3 - "${gh_app_read_work}/oidc.json" "${gh_app_read_work}/broker-request-headers" <<'PY'
import json, os, re, sys
try:
	with open(sys.argv[1], encoding="utf-8") as handle:
		value = json.load(handle).get("value")
except (OSError, ValueError, AttributeError):
	sys.exit(1)
if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{20,8192}", value):
	sys.exit(1)
print(f"::add-mask::{value}", flush=True)
fd = os.open(sys.argv[2], os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
with os.fdopen(fd, "w", encoding="utf-8") as handle:
	handle.write(f"Authorization: Bearer {value}\n")
PY
	then
		finish_failed "${op}" error oidc_invalid
	fi
	rm -f -- "${gh_app_read_work}/oidc.json"

	# The broker: exactly one POST. scope is own|fleet (validated by callers).
	# Counted only now, so an OIDC failure does not use up a broker request.
	write_state broker_requests "$((count + 1))" || finish_failed "${op}" error state_write_failed
	broker_code="$(curl -sS -o "${gh_app_read_work}/broker.json" -w '%{http_code}' \
		--max-time "${gh_app_read_timeout}" --connect-timeout "${gh_app_read_connect_timeout}" -X POST \
		-H @"${gh_app_read_work}/broker-request-headers" -H 'Content-Type: application/json' \
		--data "{\"scope\":\"${scope}\"}" \
		"${gh_app_read_route}" 2>/dev/null)"
	broker_curl_rc=$?
	rm -f -- "${gh_app_read_work}/broker-request-headers"
	[[ "${broker_code}" =~ ^[1-5][0-9][0-9]$ ]] || broker_code="000"
	[ "${broker_curl_rc}" -eq 0 ] || [ "${broker_code}" != "200" ] || broker_code="000"
	if [ "${broker_code}" != "200" ]; then
		error_code="$(python3 -c 'import json,re,sys; e=json.load(open(sys.argv[1])).get("error",""); print(e if isinstance(e, str) and re.fullmatch(r"[a-z_]{1,40}", e) else "")' "${gh_app_read_work}/broker.json" 2>/dev/null || true)"
		case "${broker_code}" in
			000) finish_failed "${op}" error broker_unreachable ;;
			4[0-9][0-9]) finish_failed "${op}" refused "${error_code:-http_${broker_code}}" ;;
			5[0-9][0-9]) finish_failed "${op}" error "${error_code:-broker_unavailable_${broker_code}}" ;;
			*) finish_failed "${op}" error "http_${broker_code}" ;;
		esac
	fi
	# Mask first, then write each file 0600 (O_NOFOLLOW, atomic rename).
	if ! python3 - "${gh_app_read_work}/broker.json" "${gh_app_read_dir}" <<'PY'
import json, os, re, sys, unicodedata
from datetime import datetime

try:
	with open(sys.argv[1], encoding="utf-8") as handle:
		body = json.load(handle)
except (OSError, ValueError):
	sys.exit(1)
if not isinstance(body, dict):
	sys.exit(1)
token = body.get("token")
if not isinstance(token, str):
	sys.exit(1)
token = token.strip()
if not token:
	sys.exit(1)
if any(ch.isspace() or unicodedata.category(ch).startswith("C") for ch in token):
	# Rejected, but mask its printable pieces anyway; it is never written.
	for piece in re.split(r"\s+", token):
		if piece and not any(unicodedata.category(ch).startswith("C") for ch in piece):
			print(f"::add-mask::{piece}", flush=True)
	sys.exit(1)
print(f"::add-mask::{token}", flush=True)
expires_at = body.get("expires_at")
if not isinstance(expires_at, str) or not re.fullmatch(r"[0-9T:.+\-Z]{10,40}", expires_at):
	sys.exit(1)
try:
	parsed = datetime.fromisoformat(expires_at[:-1] + "+00:00" if expires_at.endswith("Z") else expires_at)
except ValueError:
	sys.exit(1)
if parsed.tzinfo is None or "T" not in expires_at:
	sys.exit(1)
expires_epoch = int(parsed.timestamp())


def write(name, text):
	final = os.path.join(sys.argv[2], name)
	tmp = os.path.join(sys.argv[2], f".{name}.tmp.{os.getpid()}")
	try:
		os.unlink(tmp)
	except FileNotFoundError:
		pass
	fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
	with os.fdopen(fd, "w", encoding="utf-8") as handle:
		handle.write(text)
	os.replace(tmp, final)


try:
	write("token", token)
	write("expires_at", expires_at)
	write("expires_epoch", str(expires_epoch))
except OSError:
	sys.exit(2)
PY
	then
		finish_failed "${op}" error broker_response_invalid
	fi
	finish "${op}" granted ok
}

cmd_fetch()
{
	local scope="own"
	while [ "$#" -gt 0 ]; do
		case "$1" in
			--scope) scope="${2-}"; shift; [ "$#" -eq 0 ] || shift ;;
			--scope=*) scope="${1#--scope=}"; shift ;;
			*) gh_app_read_enabled || finish fetch skipped disabled; finish fetch error usage ;;
		esac
	done
	gh_app_read_enabled || finish fetch skipped disabled
	case "${scope}" in own|fleet) ;; *) finish fetch error scope_invalid ;; esac
	if [ -z "${ACTIONS_ID_TOKEN_REQUEST_URL:-}" ] || [ -z "${ACTIONS_ID_TOKEN_REQUEST_TOKEN:-}" ]; then
		finish fetch skipped oidc_unavailable
	fi
	command -v curl >/dev/null 2>&1 || finish fetch skipped curl_missing
	command -v python3 >/dev/null 2>&1 || finish fetch skipped python_missing
	resolve_dir || finish fetch error dir_invalid
	resolve_route fetch
	mkdir -p -- "${gh_app_read_dir}" 2>/dev/null || finish fetch error dir_failed
	[ ! -L "${gh_app_read_dir}" ] || finish fetch error dir_invalid
	chmod 0700 "${gh_app_read_dir}" 2>/dev/null || finish fetch error dir_failed
	write_state scope "${scope}" || finish fetch error state_write_failed
	# Best effort: the refresh in gh_read (and its release-gate twin) reuses
	# the exact helper, and so the config, that this fetch ran from.
	gh_app_read_self="${script_dir}/$(basename -- "${BASH_SOURCE[0]}")"
	[[ "${gh_app_read_self}" =~ [[:cntrl:]] ]] || write_state helper_path "${gh_app_read_self}" || true
	# Only the folder path goes to later steps, and only into a regular file.
	if [ -n "${GITHUB_ENV:-}" ] && [ -f "${GITHUB_ENV}" ] && [ ! -L "${GITHUB_ENV}" ]; then
		printf 'GH_APP_READ_TOKEN_DIR=%s\n' "${gh_app_read_dir}" >> "${GITHUB_ENV}" 2>/dev/null || true
	fi
	request_token fetch "${scope}"
}

# refresh_due: 0 when the token needs renewing and the throttle allows it.
refresh_due()
{
	local now expires last
	now="$(date +%s)"
	expires="$(read_int_file "${gh_app_read_dir}/expires_epoch")"
	if [ -f "${gh_app_read_dir}/token" ] && [ "$((expires - now))" -ge "${gh_app_read_min_left_secs}" ]; then
		return 1
	fi
	# The job's broker requests are used up: never due again (a silent no-op,
	# so per-read callers do not repeat the refusal), but still drop an
	# expired token, as after any other failed attempt. The prune runs only
	# under the refresh lock (`refresh_due locked`), so it cannot delete a
	# token the lock holder is still writing; before the lock this answers
	# "due" only when an expired token is left to drop.
	if [ "$(read_int_file "${gh_app_read_dir}/broker_requests")" -ge "${gh_app_read_request_cap}" ]; then
		if [ "${1:-}" = locked ]; then
			prune_expired_token
			return 1
		fi
		[ -f "${gh_app_read_dir}/token" ] && [ "${expires}" -le "${now}" ] && return 0
		return 1
	fi
	last="$(read_int_file "${gh_app_read_dir}/last_attempt")"
	[ "$((now - last))" -ge "${gh_app_read_throttle_secs}" ] || return 1
	return 0
}

cmd_refresh()
{
	local scope mtime now
	gh_app_read_enabled || finish_quiet
	resolve_dir || finish_quiet
	[ -d "${gh_app_read_dir}" ] || finish_quiet
	if [ -z "${ACTIONS_ID_TOKEN_REQUEST_URL:-}" ] || [ -z "${ACTIONS_ID_TOKEN_REQUEST_TOKEN:-}" ]; then
		finish_quiet
	fi
	command -v curl >/dev/null 2>&1 || finish_quiet
	command -v python3 >/dev/null 2>&1 || finish_quiet
	refresh_due || finish_quiet
	if command -v flock >/dev/null 2>&1; then
		[ ! -L "${gh_app_read_dir}/lock" ] || finish_quiet
		exec 9>>"${gh_app_read_dir}/lock" || finish_quiet
		flock -x -w 10 9 || finish_quiet
	else
		if ! mkdir -- "${gh_app_read_dir}/lock.d" 2>/dev/null; then
			now="$(date +%s)"
			mtime="$(stat -c %Y -- "${gh_app_read_dir}/lock.d" 2>/dev/null || stat -f %m -- "${gh_app_read_dir}/lock.d" 2>/dev/null || echo "${now}")"
			[[ "${mtime}" =~ ^[0-9]+$ ]] || mtime="${now}"
			[ "$((now - mtime))" -gt 60 ] || finish_quiet
			rmdir -- "${gh_app_read_dir}/lock.d" 2>/dev/null || finish_quiet
			mkdir -- "${gh_app_read_dir}/lock.d" 2>/dev/null || finish_quiet
		fi
		gh_app_read_lock_dir_held="${gh_app_read_dir}/lock.d"
	fi
	# Re-check under the lock, so N parallel callers make one request.
	refresh_due locked || finish_quiet
	scope="$(head -c 16 -- "${gh_app_read_dir}/scope" 2>/dev/null || true)"
	case "${scope}" in own|fleet) ;; *) scope=own ;; esac
	resolve_route refresh
	request_token refresh "${scope}"
}

cmd_cleanup()
{
	dir_path_ok || finish cleanup skipped dir_invalid
	if [ -L "${gh_app_read_dir}" ]; then
		rm -f -- "${gh_app_read_dir}" 2>/dev/null || finish cleanup error remove_failed
		finish cleanup removed ok
	fi
	[ -e "${gh_app_read_dir}" ] || finish cleanup skipped absent
	[ -d "${gh_app_read_dir}" ] || finish cleanup skipped dir_invalid
	rm -rf -- "${gh_app_read_dir}" 2>/dev/null
	[ ! -e "${gh_app_read_dir}" ] || finish cleanup error remove_failed
	finish cleanup removed ok
}

case "${1:-}" in
	fetch) shift; cmd_fetch "$@" ;;
	refresh) cmd_refresh ;;
	cleanup) cmd_cleanup ;;
	*) finish unknown error usage ;;
esac
# Every path above ends through finish/finish_quiet; this is a backstop.
# shellcheck disable=SC2317
exit 0
