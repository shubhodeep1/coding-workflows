#!/usr/bin/env bash
# alert_triage_watchdog.sh — daily check that the hourly alert triage is alive
# (alert triage plan Phase 5, decision Q11, Refs #9394;
# docs/plans/alert-triage-auto-heal-plan.md).
#
# Body of the "Alert triage watchdog" step in
# .github/workflows/workflow-log-analysis.yml (job collect-logs, daily
# 06:00 UTC cron and workflow_dispatch). Alert triage escalates through
# Telegram itself, so when it stops running nobody hears about it; this step
# sends one direct ERROR message when either check is stale:
#   - the last successful alert-triage.yml run is older than the threshold, or
#     none of the 5 newest runs succeeded;
#   - the oldest unprocessed inbox record (no done/<key> marker on
#     ai/alert-inbox) is older than the threshold.
#
# Cost per run: nothing when the switch is off or alert-triage.yml is absent;
# otherwise exactly one API call (gh_retry gh api
# repos/<repo>/actions/workflows/alert-triage.yml/runs?per_page=5) and one
# depth-1 git fetch of ai/alert-inbox. The token reaches git only through
# GIT_CONFIG_* env (never argv or the URL) and only for https remotes.
# A failed read logs its outcome and never pages by itself (a single fetch
# cannot tell a missing branch from a network error); when the other check is
# stale, the message says that read failed instead of giving its values. The message is sent with
# tg_send_msg_direct, which skips alert inbox capture, so it never loops back
# into the inbox; it carries only counts, hours, the threshold and the run URL
# (never inbox text). Fail open: the script always exits 0.
#
# Variables (every one has a default):
#   ALERT_TRIAGE_ENABLED                 `true` runs the check (default false)
#   ALERT_TRIAGE_WATCHDOG_STALE_HOURS    threshold in hours, integer 1-168 (default 3)
#   ALERT_TRIAGE_WATCHDOG_WORKFLOW_FILE  alert triage workflow file
#                                        (default <repo root>/.github/workflows/alert-triage.yml)
#   ALERT_TRIAGE_WATCHDOG_REMOTE_URL     inbox remote
#                                        (default ${GITHUB_SERVER_URL}/${GITHUB_REPOSITORY}.git)
#   ALERT_TRIAGE_WATCHDOG_DIR            scratch directory (default ${RUNNER_TEMP:-/tmp}/alert-triage-watchdog)
#   GITHUB_REPOSITORY                    default shubhodeep1/coding-workflows
#   GITHUB_SERVER_URL                    default https://github.com
#   GITHUB_RUN_ID                        default 0 (run URL in the message)
#   GH_TOKEN (fallback GITHUB_TOKEN)     job token for the runs read and the fetch
#   TG_BOT_SECRET / TG_ADMIN_CHAT_ID / ALERT_MSG_LEVEL   scripts/tg_helpers.sh
#
# Log lines (stdout, stable prefix ALERT_TRIAGE_WATCHDOG):
#   ALERT_TRIAGE_WATCHDOG skip reason=disabled|no_workflow
#   ALERT_TRIAGE_WATCHDOG config reason=bad_stale_hours
#   ALERT_TRIAGE_WATCHDOG runs outcome=ok|failed last_success=<iso|none> age_hours=<n|none|unknown>
#   ALERT_TRIAGE_WATCHDOG inbox outcome=ok|unavailable|failed unprocessed=<n> oldest_age_hours=<n|none>
#   ALERT_TRIAGE_WATCHDOG result outcome=healthy|stale stale_run=<true|false> stale_inbox=<true|false> alert=sent|not_delivered|telegram_unconfigured|none
#   ALERT_TRIAGE_WATCHDOG error reason=<token>

set -uo pipefail

ATW_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ATW_REPO_ROOT="$(dirname "${ATW_SCRIPT_DIR}")"
ATW_BRANCH="ai/alert-inbox"
export PYTHONDONTWRITEBYTECODE=1
export GIT_TERMINAL_PROMPT=0

atw_log()
{
	printf 'ALERT_TRIAGE_WATCHDOG %s\n' "$*"
}

# atw_git DIR TOKEN REMOTE SERVER ARGS — git on the scratch clone, bounded
# to 120 s; an https remote gets the token as an extra header through
# GIT_CONFIG_* (never on argv, never logged), as _at_git in
# alert_triage_route.sh does.
atw_git()
{
	local dir="$1" token="$2" remote="$3" server="$4"
	shift 4
	if [ -n "${token}" ] && [[ "${remote}" == https://* ]]; then
		GIT_CONFIG_COUNT=1 \
		GIT_CONFIG_KEY_0="http.${server}/.extraheader" \
		GIT_CONFIG_VALUE_0="AUTHORIZATION: basic $(printf 'x-access-token:%s' "${token}" | base64 | tr -d '\n')" \
			timeout 120 git -C "${dir}" "$@"
	else
		timeout 120 git -C "${dir}" "$@"
	fi
}

atw_main()
{
	local enabled workflow_file stale_hours repo server run_id remote base work token
	enabled="$(printf '%s' "${ALERT_TRIAGE_ENABLED:-false}" | tr '[:upper:]' '[:lower:]')"
	if [ "${enabled}" != "true" ]; then
		atw_log "skip reason=disabled"
		return 0
	fi
	workflow_file="${ALERT_TRIAGE_WATCHDOG_WORKFLOW_FILE:-${ATW_REPO_ROOT}/.github/workflows/alert-triage.yml}"
	if [ ! -f "${workflow_file}" ]; then
		atw_log "skip reason=no_workflow"
		return 0
	fi

	stale_hours="${ALERT_TRIAGE_WATCHDOG_STALE_HOURS:-3}"
	if ! [[ "${stale_hours}" =~ ^[0-9]{1,3}$ ]] || [ "$((10#${stale_hours}))" -lt 1 ] || [ "$((10#${stale_hours}))" -gt 168 ]; then
		atw_log "config reason=bad_stale_hours"
		stale_hours=3
	fi
	stale_hours="$((10#${stale_hours}))"

	repo="${GITHUB_REPOSITORY:-shubhodeep1/coding-workflows}"
	server="${GITHUB_SERVER_URL:-https://github.com}"
	run_id="${GITHUB_RUN_ID:-0}"
	if ! [[ "${repo}" =~ ^[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}$ ]] || ! [[ "${run_id}" =~ ^[0-9]{1,20}$ ]]; then
		atw_log "error reason=bad_run_context"
		return 0
	fi
	remote="${ALERT_TRIAGE_WATCHDOG_REMOTE_URL:-${server}/${repo}.git}"
	token="${GH_TOKEN:-${GITHUB_TOKEN:-}}"

	base="${ALERT_TRIAGE_WATCHDOG_DIR:-${RUNNER_TEMP:-/tmp}/alert-triage-watchdog}"
	if ! mkdir -p "${base}" || ! work="$(mktemp -d "${base}/run.XXXXXX")"; then
		atw_log "error reason=no_scratch_dir"
		return 0
	fi
	# The scratch directory was created by this run (mktemp) and is removed
	# when the subshell running atw_main exits.
	# shellcheck disable=SC2064
	trap "rm -rf -- '${work}'" EXIT

	# --- runs read: exactly one API call ------------------------------------
	local runs_rc=1
	if [ -f "${ATW_SCRIPT_DIR}/gh_helpers.sh" ]; then
		# shellcheck source=gh_helpers.sh
		# shellcheck disable=SC1091
		source "${ATW_SCRIPT_DIR}/gh_helpers.sh"
	fi
	if declare -F gh_retry >/dev/null 2>&1; then
		runs_rc=0
		gh_retry gh api "repos/${repo}/actions/workflows/alert-triage.yml/runs?per_page=5" > "${work}/runs.json" 2>/dev/null || runs_rc=$?
	fi

	# --- inbox read: exactly one git fetch ----------------------------------
	local inbox_rc=1
	if git init -q "${work}/inbox" >/dev/null 2>&1 \
		&& git -C "${work}/inbox" remote add origin "${remote}" >/dev/null 2>&1 \
		&& atw_git "${work}/inbox" "${token}" "${remote}" "${server}" \
			fetch -q --no-tags --depth=1 origin "+refs/heads/${ATW_BRANCH}:refs/remotes/origin/${ATW_BRANCH}" >/dev/null 2>&1 \
		&& git -C "${work}/inbox" checkout -q --detach "refs/remotes/origin/${ATW_BRANCH}" >/dev/null 2>&1; then
		inbox_rc=0
	fi

	# --- evaluate ------------------------------------------------------------
	local verdict
	verdict="$(python3 -B - "${ATW_SCRIPT_DIR}" "${work}/runs.json" "${runs_rc}" "${work}/inbox" "${inbox_rc}" "${stale_hours}" <<'PY'
import datetime
import json
import re
import sys
from pathlib import Path

scripts_dir, runs_path, runs_rc, inbox_dir, inbox_rc, stale_hours = sys.argv[1:7]
threshold = float(int(stale_hours))
now = datetime.datetime.now(datetime.timezone.utc)


def utc(value):
	if not isinstance(value, str) or not value:
		return None
	text = value.strip()
	if text.endswith("Z"):
		text = text[:-1] + "+00:00"
	try:
		parsed = datetime.datetime.fromisoformat(text)
	except ValueError:
		return None
	if parsed.tzinfo is None:
		parsed = parsed.replace(tzinfo=datetime.timezone.utc)
	return parsed.astimezone(datetime.timezone.utc)


def hours_since(moment):
	return max(0.0, (now - moment).total_seconds() / 3600.0)


out = {}

# Runs: the newest successful run among the (at most 5) listed.
runs = None
if runs_rc == "0":
	try:
		doc = json.loads(Path(runs_path).read_text(encoding="utf-8"))
		if isinstance(doc, dict) and isinstance(doc.get("workflow_runs"), list):
			runs = [run for run in doc["workflow_runs"] if isinstance(run, dict)]
	except (OSError, ValueError, UnicodeDecodeError):
		runs = None
if runs is None:
	out.update(runs_outcome="failed", last_success="none", run_age_hours="unknown", stale_run="false")
else:
	successes = [utc(run.get("updated_at")) for run in runs if run.get("conclusion") == "success"]
	successes = [moment for moment in successes if moment is not None]
	if successes:
		last = max(successes)
		age = hours_since(last)
		out.update(
			runs_outcome="ok",
			last_success=last.strftime("%Y-%m-%dT%H:%M:%SZ"),
			run_age_hours=f"{age:.1f}",
			stale_run="true" if age > threshold else "false",
		)
	else:
		out.update(runs_outcome="ok", last_success="none", run_age_hours="none", stale_run="true")

# Inbox: the oldest record without a done/<key> marker (triage's own rules).
if inbox_rc != "0":
	out.update(inbox_outcome="unavailable", unprocessed="0", oldest_age_hours="none", stale_inbox="false")
else:
	try:
		sys.path.insert(0, scripts_dir)
		import alert_triage as at  # noqa: E402

		date_re = getattr(at, "_RECORD_DATE_RE", None) or re.compile(r"\Ainbox/([0-9]{4})/([0-9]{2})/([0-9]{2})/([0-9]{2})/")
		root = Path(inbox_dir)
		done = at.done_keys(root)
		count = 0
		oldest = None
		for entry in at.load_records(root):
			if entry["key"] in done:
				continue
			record = entry.get("record")
			moment = at.parse_time(record.get("captured_at")) if isinstance(record, dict) else None
			if moment is None:
				match = date_re.match(entry.get("path", ""))
				if match:
					try:
						moment = datetime.datetime(*(int(part) for part in match.groups()), tzinfo=datetime.timezone.utc)
					except ValueError:
						moment = None
			if moment is None:
				continue
			count += 1
			if oldest is None or moment < oldest:
				oldest = moment
		if oldest is None:
			out.update(inbox_outcome="ok", unprocessed=str(count), oldest_age_hours="none", stale_inbox="false")
		else:
			age = hours_since(oldest)
			out.update(
				inbox_outcome="ok",
				unprocessed=str(count),
				oldest_age_hours=f"{age:.1f}",
				stale_inbox="true" if age > threshold else "false",
			)
	except Exception:  # noqa: BLE001 - fail open, the runs verdict still stands
		out.update(inbox_outcome="failed", unprocessed="0", oldest_age_hours="none", stale_inbox="false")

print(" ".join(f"{key}={value}" for key, value in out.items()))
PY
)" || verdict=""
	if [ -z "${verdict}" ]; then
		atw_log "error reason=evaluate_failed"
		return 0
	fi

	local tok runs_outcome="failed" last_success="none" run_age_hours="unknown" stale_run="false"
	local inbox_outcome="failed" unprocessed="0" oldest_age_hours="none" stale_inbox="false"
	for tok in ${verdict}; do
		case "${tok}" in
			runs_outcome=*) runs_outcome="${tok#*=}" ;;
			last_success=*) last_success="${tok#*=}" ;;
			run_age_hours=*) run_age_hours="${tok#*=}" ;;
			stale_run=*) stale_run="${tok#*=}" ;;
			inbox_outcome=*) inbox_outcome="${tok#*=}" ;;
			unprocessed=*) unprocessed="${tok#*=}" ;;
			oldest_age_hours=*) oldest_age_hours="${tok#*=}" ;;
			stale_inbox=*) stale_inbox="${tok#*=}" ;;
		esac
	done
	atw_log "runs outcome=${runs_outcome} last_success=${last_success} age_hours=${run_age_hours}"
	atw_log "inbox outcome=${inbox_outcome} unprocessed=${unprocessed} oldest_age_hours=${oldest_age_hours}"

	if [ "${stale_run}" != "true" ] && [ "${stale_inbox}" != "true" ]; then
		atw_log "result outcome=healthy stale_run=false stale_inbox=false alert=none"
		return 0
	fi

	# --- alert: at most one message per run ---------------------------------
	local alert="telegram_unconfigured" msg msg_id="" run_url
	run_url="${server}/${repo}/actions/runs/${run_id}"
	if [ -f "${ATW_SCRIPT_DIR}/tg_helpers.sh" ]; then
		# shellcheck source=tg_helpers.sh
		# shellcheck disable=SC1091
		source "${ATW_SCRIPT_DIR}/tg_helpers.sh"
	fi
	if declare -F tg_alert_configured >/dev/null 2>&1 && declare -F tg_send_msg_direct >/dev/null 2>&1 && tg_alert_configured ERROR; then
		msg="Alert triage watchdog: the hourly alert triage in ${repo} looks stuck (threshold ${stale_hours} h)."
		msg+=$'\n'
		if [ "${stale_run}" = "true" ]; then
			if [ "${last_success}" = "none" ]; then
				msg+="- STALE runs: no success in the last 5 alert-triage.yml runs."
			else
				msg+="- STALE runs: last successful alert-triage.yml run ${run_age_hours} h ago (${last_success})."
			fi
		elif [ "${runs_outcome}" = "failed" ]; then
			msg+="- Runs: read failed (see ALERT_TRIAGE_WATCHDOG log)."
		else
			msg+="- Runs: last successful alert-triage.yml run ${run_age_hours} h ago."
		fi
		msg+=$'\n'
		if [ "${stale_inbox}" = "true" ]; then
			msg+="- STALE inbox: ${unprocessed} unprocessed record(s) on ${ATW_BRANCH}, oldest ${oldest_age_hours} h old."
		elif [ "${inbox_outcome}" != "ok" ]; then
			# unavailable|failed: the 0 / none values are fallbacks, not a count.
			msg+="- Inbox: read ${inbox_outcome} (see ALERT_TRIAGE_WATCHDOG log)."
		elif [ "${oldest_age_hours}" = "none" ]; then
			msg+="- Inbox: no unprocessed records."
		else
			msg+="- Inbox (${inbox_outcome}): ${unprocessed} unprocessed record(s), oldest ${oldest_age_hours} h."
		fi
		msg+=$'\n'
		msg+="Check alert-triage.yml and the ALERT_TRIAGE log lines. Run: ${run_url}"
		msg_id="$(tg_send_msg_direct "${msg}" "ERROR")" || msg_id=""
		if [ -n "${msg_id}" ]; then
			alert="sent"
		else
			alert="not_delivered"
		fi
	fi
	atw_log "result outcome=stale stale_run=${stale_run} stale_inbox=${stale_inbox} alert=${alert}"
	return 0
}

# Fail open: atw_main runs in a subshell so even a `set -u` abort inside it
# cannot fail the analysis job; the script always exits 0.
( atw_main "$@" ) || atw_log "error reason=unexpected"
exit 0
