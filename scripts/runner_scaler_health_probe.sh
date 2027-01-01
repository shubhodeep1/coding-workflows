#!/usr/bin/env bash
# runner_scaler_health_probe.sh — probe the runner scaler's /healthz and send
# a Telegram alert only when its state changes (up -> down, down -> up).
#
# Used by .github/workflows/runner-scaler-health-probe.yml. DigitalOcean
# Uptime alerts cannot reach Telegram, so this is the scaler's outage alert.
#
# Env:
#   RUNNER_SCALER_HEALTH_URL   URL to probe (required, https://)
#   PROBE_STATE_FILE           file holding the previous state, "up" or "down";
#                              missing or unreadable counts as "up"
#   PROBE_ATTEMPTS             attempts before declaring down (default 3)
#   PROBE_RETRY_DELAY          seconds between attempts (default 20)
#   PROBE_CURL_TIMEOUT         per-attempt timeout in seconds (default 10)
#   TG_BOT_SECRET, TG_ADMIN_CHAT_ID  Telegram; without them a change is only logged
#   ALERT_MSG_LEVEL            tg_helpers.sh threshold (default WARNING); a
#                              filtered alert logs alert=suppressed
#
# A failed send (alert=failed) keeps the previous state in PROBE_STATE_FILE,
# so the next run sees the same change and retries the alert.
#
# Always exits 0 once the inputs are valid: an outage is reported by Telegram
# and by the RUNNER_SCALER_PROBE log line, never by a failed run.
set -uo pipefail

url="${RUNNER_SCALER_HEALTH_URL:-}"
state_file="${PROBE_STATE_FILE:-}"
attempts="${PROBE_ATTEMPTS:-3}"
delay="${PROBE_RETRY_DELAY:-20}"
curl_timeout="${PROBE_CURL_TIMEOUT:-10}"

case "${url}" in
	https://*) ;;
	*) echo "RUNNER_SCALER_PROBE outcome=config_invalid reason=url"; exit 2 ;;
esac
if [ -z "${state_file}" ]; then
	echo "RUNNER_SCALER_PROBE outcome=config_invalid reason=state_file"
	exit 2
fi
for n in "${attempts}" "${delay}" "${curl_timeout}"; do
	case "${n}" in
		''|*[!0-9]*) echo "RUNNER_SCALER_PROBE outcome=config_invalid reason=number"; exit 2 ;;
	esac
done
[ "${attempts}" -ge 1 ] || attempts=1

prev="up"
if [ -f "${state_file}" ] && [ ! -L "${state_file}" ]; then
	case "$(head -c 8 "${state_file}" 2>/dev/null | tr -d '[:space:]')" in
		down) prev="down" ;;
	esac
fi

code="000"
cur="down"
i=1
while [ "${i}" -le "${attempts}" ]; do
	code="$(curl -sS -o /dev/null -w '%{http_code}' --max-time "${curl_timeout}" --proto '=https' --max-redirs 0 "${url}" 2>/dev/null)" || true
	case "${code}" in
		[0-9][0-9][0-9]) ;;
		*) code="000" ;;
	esac
	if [ "${code}" = "200" ]; then
		cur="up"
		break
	fi
	if [ "${i}" -lt "${attempts}" ]; then
		sleep "${delay}"
	fi
	i=$((i + 1))
done
[ "${i}" -le "${attempts}" ] || i="${attempts}"

# Written after the alert block: a failed send keeps ${prev} so it is retried.
save_state="${cur}"

change="none"
if [ "${prev}" = "up" ] && [ "${cur}" = "down" ]; then
	change="down"
elif [ "${prev}" = "down" ] && [ "${cur}" = "up" ]; then
	change="recovered"
fi

alert="none"
if [ "${change}" != "none" ]; then
	if [ "${change}" = "down" ]; then
		msg="runner-scaler is DOWN: ${url} returned HTTP ${code} on ${attempts} attempts. Consumer jobs routed to do-runner may queue until it recovers. Check the App Platform app runner-scaler (DigitalOcean team My Team)."
		level="CRITICAL"
	else
		msg="runner-scaler recovered: ${url} returns HTTP 200 again."
		level="WARNING"
	fi
	if [ -n "${TG_BOT_SECRET:-}" ] && [ -n "${TG_ADMIN_CHAT_ID:-${TG_CHAT_ID:-}}" ]; then
		_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
		# shellcheck source=tg_helpers.sh
		# shellcheck disable=SC1091
		source "${_dir}/tg_helpers.sh"
		if ! tg_alert_configured "${level}"; then
			# Dropped on purpose by ALERT_MSG_LEVEL: not a failure, no retry.
			alert="suppressed"
		else
			# stderr stays in the job log: tg_helpers prints the reason as a
			# ::warning:: (never the bot token).
			msg_id="$(tg_send_msg_direct "${msg}" "${level}")" || msg_id=""
			if [ -n "${msg_id}" ]; then
				alert="sent"
			else
				alert="failed"
				save_state="${prev}"
			fi
		fi
	else
		alert="unconfigured"
	fi
fi

printf '%s\n' "${save_state}" > "${state_file}"

echo "RUNNER_SCALER_PROBE outcome=${cur} prev=${prev} change=${change} http=${code} attempts=${i} alert=${alert}"
exit 0
