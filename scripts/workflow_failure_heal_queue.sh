#!/usr/bin/env bash
#
# workflow_failure_heal_queue.sh — first-come, first-served queue for the heal
# intake (.github/workflows/workflow-failure-heal-intake.yml).
#
# The intake used to share one workflow-level concurrency group. GitHub keeps
# one running and one pending run per group and cancels the pending run when a
# newer one is queued, so in a burst every report but the first and the last
# was lost before it was read (about 15 cancelled intake runs on 2026-10-21).
# The group is now per run, and the dedup / lineage / budget decisions are
# serialised here instead, by waiting rather than by cancelling:
#
#   acquire  Find the open `ai:heal-intake-queue` issue written by the pipeline
#            login (create it when there is none), post this run's ticket
#            comment, and wait until no live ticket is older than it
#            (`workflow_failure_heal.py heal-queue position`). Stale tickets
#            ahead (lease expired, run completed or re-attempted, an earlier
#            ticket of this run) are deleted. The oldest live ticket's run is
#            read at most once per HEAL_INTAKE_QUEUE_HOLDER_CHECK_SECONDS.
#            Exports HEAL_INTAKE_QUEUE_ISSUE, HEAL_INTAKE_QUEUE_TICKET_ID and
#            HEAL_INTAKE_QUEUE_WAITED_SECONDS through GITHUB_ENV; the intake
#            adds the wait to WORKFLOW_HEAL_REPORT_MAX_AGE_SECONDS so a report
#            is not rejected as stale for the time it spent queued.
#   release  Delete this run's ticket (run it with `if: always()`).
#   held-upsert | held-list | held-delete | held-replay
#            Held reports of the duplicate-issue gate, kept as signed comments
#            on the same queue issue (see "held reports" below). Unlike
#            acquire / release, these exit 1 on failure and ignore
#            HEAL_INTAKE_QUEUE_ENABLED.
#
# Never drops a report: when the queue cannot be used (no login, issue or
# ticket, unreadable comments, or HEAL_INTAKE_QUEUE_MAX_WAIT_SECONDS passed)
# the run proceeds without the queue (`outcome=unlocked reason=<r>`, one
# WARNING). The worst case is then two intakes deciding at once, which can at
# most duplicate a heal issue, instead of losing the report. Every exit is 0.
#
# Env (all optional):
#   HEAL_INTAKE_QUEUE_ENABLED              "false" (any letter case) turns the queue off;
#                                          the workflow then restores the shared
#                                          concurrency group (default true)
#   HEAL_INTAKE_QUEUE_JOB                  intake | recovery-scan (default intake)
#   HEAL_INTAKE_QUEUE_POLL_SECONDS         seconds between queue reads (default 20; grows
#                                          with the wait to at most three times this)
#   HEAL_INTAKE_QUEUE_MAX_WAIT_SECONDS     wait before proceeding unlocked (default 4800)
#   HEAL_INTAKE_QUEUE_LEASE_SECONDS        age after which a ticket no longer counts (default 10800)
#   HEAL_INTAKE_QUEUE_HOLDER_CHECK_SECONDS min seconds between reads of one holder's run (default 300)
#   GITHUB_REPOSITORY, GITHUB_RUN_ID, GITHUB_RUN_ATTEMPT, GITHUB_ENV, RUNNER_TEMP, GH_TOKEN
#   WORKFLOW_HEAL_PY                       helper (default: beside this script)
#
# GitHub API calls (CLAUDE.md §15). No earlier step of either job reads the
# login, the queue issue or its comments, so none can be reused. acquire: one
# `user` read, one open-issue list, one ticket post, then one comment list per
# poll (tickets are deleted after use, so the list stays one page), plus one
# run read per holder per HOLDER_CHECK window and one delete per stale ticket.
# The queue issue is created (with its label, a re-list and, on a lost create
# race, a close) only when none is open. release: one delete. A run that finds
# the queue empty costs five calls in all.
#
# The two reads in the wait loop go through gh_read (issue #9888), so they
# use the job token when the workflow exports GH_READ_TOKEN. Their stderr
# is dropped except the contractual GH_READ_FALLBACK line.
#
# Log lines are prefixed WORKFLOW_HEAL_QUEUE.

set -uo pipefail

log()
{
	echo "WORKFLOW_HEAL_QUEUE $*"
}

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "${script_dir}/gh_helpers.sh" 2>/dev/null || true
type gh_retry >/dev/null 2>&1 || gh_retry() { "$@"; }
# gh_read (issue #9888) moves polling reads to the job token; without
# gh_helpers.sh it is plain gh on the PAT, as before.
type gh_read >/dev/null 2>&1 || gh_read() { if [ "${1:-}" = "--same-repo-only" ]; then shift; fi; gh "$@"; }
# shellcheck disable=SC1091
source "${script_dir}/tg_helpers.sh" 2>/dev/null || true
type tg_send_msg >/dev/null 2>&1 || tg_send_msg() { :; }
# shellcheck disable=SC1091
source "${script_dir}/label_helpers.sh" 2>/dev/null || true
type ensure_label_exists >/dev/null 2>&1 || ensure_label_exists() { :; }
export PYTHONDONTWRITEBYTECODE=1

MODE="${1:-}"
SELF_REPO="${GITHUB_REPOSITORY:-}"
RUN_ID="${GITHUB_RUN_ID:-}"
RUN_ATTEMPT="${GITHUB_RUN_ATTEMPT:-1}"
[[ "${RUN_ATTEMPT}" =~ ^[1-9][0-9]{0,3}$ ]] || RUN_ATTEMPT=1
JOB="${HEAL_INTAKE_QUEUE_JOB:-intake}"
HEAL_PY="${WORKFLOW_HEAL_PY:-${script_dir}/workflow_failure_heal.py}"
QUEUE_LABEL="ai:heal-intake-queue"
RUN_URL="${GITHUB_SERVER_URL:-https://github.com}/${SELF_REPO}/actions/runs/${RUN_ID}"

_seconds_or_default()
{
	local value="${1:-}" fallback="$2"
	case "${value}" in
		''|*[!0-9]*) printf '%s' "${fallback}" ;;
		*) printf '%s' "$((10#${value}))" ;;
	esac
}
POLL_SECONDS="$(_seconds_or_default "${HEAL_INTAKE_QUEUE_POLL_SECONDS:-}" 20)"
MAX_WAIT_SECONDS="$(_seconds_or_default "${HEAL_INTAKE_QUEUE_MAX_WAIT_SECONDS:-}" 4800)"
LEASE_SECONDS="$(_seconds_or_default "${HEAL_INTAKE_QUEUE_LEASE_SECONDS:-}" 10800)"
[ "${LEASE_SECONDS}" -gt 0 ] || LEASE_SECONDS=10800
HOLDER_CHECK_SECONDS="$(_seconds_or_default "${HEAL_INTAKE_QUEUE_HOLDER_CHECK_SECONDS:-}" 300)"

_env_out()
{
	if [ -n "${GITHUB_ENV:-}" ]; then
		printf '%s=%s\n' "$1" "$2" >> "${GITHUB_ENV}"
	fi
}

# The lowest-numbered open queue issue written by the pipeline login.
_find_queue_issue()
{
	local issues_file="${WORK_DIR}/queue_issues.json"
	gh_retry gh api --method GET "repos/${SELF_REPO}/issues" -F state=open -F labels="${QUEUE_LABEL}" -F per_page=100 > "${issues_file}" 2>/dev/null || return 1
	jq -r --arg login "${LOGIN,,}" '[.[]? | select(type == "object" and .pull_request == null and ((.user.login // "") | ascii_downcase) == $login) | .number] | min // empty' "${issues_file}" 2>/dev/null
}

ENABLED="${HEAL_INTAKE_QUEUE_ENABLED:-true}"
# The held-* modes (duplicate-issue gate) do not depend on the queue switch.
if [ "${ENABLED,,}" = "false" ] && [[ "${MODE}" != held-* ]]; then
	log "outcome=skip reason=disabled mode=${MODE:-none} job=${JOB}"
	exit 0
fi

case "${MODE}" in
	acquire|release|held-upsert|held-list|held-delete|held-replay) ;;
	*)
		log "outcome=skip reason=invalid_mode"
		exit 0
		;;
esac

# --- release -------------------------------------------------------------------

if [ "${MODE}" = "release" ]; then
	TICKET_ID="${HEAL_INTAKE_QUEUE_TICKET_ID:-}"
	if ! [[ "${TICKET_ID}" =~ ^[1-9][0-9]{0,19}$ ]] || ! [[ "${SELF_REPO}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
		log "outcome=skip reason=no_ticket job=${JOB} run=${RUN_ID:-none}"
		exit 0
	fi
	# gh_retry retries a DELETE without the idempotent marker (only POST creates need it).
	if gh_retry gh api --method DELETE "repos/${SELF_REPO}/issues/comments/${TICKET_ID}" >/dev/null 2>&1; then
		log "outcome=released ticket=${TICKET_ID} job=${JOB} run=${RUN_ID}"
	else
		# The next waiter reads this run as completed and skips the ticket.
		log "outcome=release_failed ticket=${TICKET_ID} job=${JOB} run=${RUN_ID}"
	fi
	exit 0
fi

# --- held reports (duplicate-issue gate, issue-dedup-gate Phase 2) -------------
#
# When scripts/issue_dedup_gate.py answers `hold` (the gate could not decide),
# the intake keeps the report here instead of opening an issue unchecked:
#   held-upsert --key <fp> --payload-file <file>  hold one report; a held key
#                keeps its first_held_at and gets attempts+1 and the newest payload
#   held-list [--out <file>]                       verified held reports, oldest first
#   held-delete --comment-id <id>                  delete one held comment
#   held-replay                                    run the intake again on the oldest
#                HELD_REPLAY_MAX_PER_RUN held reports (recovery-scan job, hourly)
# State is one comment per fingerprint on the queue issue, its last line a
# signed `issue-dedup-gate:held:v1` marker (HMAC-SHA256 with
# AI_COMMENT_SIGNING_SECRET, scripts/issue_dedup_gate.py). A comment whose
# marker does not verify is ignored and never deleted; without the secret
# nothing is held (the intake then opens the issue unchecked). The secret
# reaches Python through the environment only. These modes exit 0 on success
# and 1 on failure (the callers fail open).
# held-replay runs the intake as a manual re-run (WORKFLOW_HEAL_REPORT_ORIGIN=
# workflow_dispatch, the payload_json path) with ISSUE_DEDUP_GATE_HELD_KEY /
# _FIRST_AT taken from the verified marker, and credits the hold age as queue
# wait (HEAL_INTAKE_QUEUE_WAITED_SECONDS) so the report is not stale for the
# time it was held. The intake's log decides the entry: `decision=hold
# outcome=held` keeps it (the intake already re-held it), `report_auth=rejected`
# drops it (WARNING), any other exit 0 is a final decision and deletes it, and
# a failed run keeps it until ISSUE_DEDUP_GATE_MAX_HOLD_HOURS + 24h, then
# drops it (WARNING); a temporary intake skip (budget, provider, capacity,
# a provenance read failure, scope runs) keeps it like a failed run, while a
# permanent provenance rejection is final. The hold age plus one intake job
# budget is credited as queue wait. Without this job's own queue ticket
# (queue off, no ticket epoch) nothing is replayed. Only comments written by
# the pipeline login count. §15 calls: held-list one `user` read and one
# comments read (plus one issue list when HEAL_INTAKE_QUEUE_ISSUE is not exported);
# held-upsert that read plus one POST or PATCH; held-replay that read plus at
# most one DELETE per replayed entry.

_held_report_queue_issue()
{
	[[ "${SELF_REPO}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || return 1
	if [[ "${HEAL_INTAKE_QUEUE_ISSUE:-}" =~ ^[1-9][0-9]{0,19}$ ]]; then
		QUEUE_ISSUE="${HEAL_INTAKE_QUEUE_ISSUE}"
		return 0
	fi
	LOGIN="$(gh_retry gh api --method GET user --jq .login 2>/dev/null | tr -d '[:space:]')"
	[[ "${LOGIN}" =~ ^[A-Za-z0-9][A-Za-z0-9-]{0,38}(\[bot\])?$ ]] || return 1
	QUEUE_ISSUE="$(_find_queue_issue)" || return 1
	[[ "${QUEUE_ISSUE}" =~ ^[1-9][0-9]{0,19}$ ]]
}

# Writes [{comment_id, key, first_held_at, attempts, payload, age_seconds}]
# (mode 0600), oldest first, for the held comments whose marker verifies.
_held_report_list()
{
	local list_out="$1" list_raw="${WORK_DIR}/held_comments.ndjson" list_counts=""
	# Only the pipeline login's own held comments count: the HMAC does not bind
	# the comment's author, so a marker copied into another account's comment
	# is rejected (same author rule as _find_queue_issue and the queue tickets).
	if [ -z "${LOGIN}" ]; then
		LOGIN="$(gh_retry gh api --method GET user --jq .login 2>/dev/null | tr -d '[:space:]')"
	fi
	if ! [[ "${LOGIN}" =~ ^[A-Za-z0-9][A-Za-z0-9-]{0,38}(\[bot\])?$ ]]; then
		log "held_list outcome=failed reason=identity_unavailable entries=0 rejected=0 issue=${QUEUE_ISSUE}"
		return 1
	fi
	# One read per run, not a polling read, so it is a plain GET (the gh_read
	# helpers are reserved for the wait loop's polling reads, issue #9888).
	if ! gh_retry gh api --method GET --paginate "repos/${SELF_REPO}/issues/${QUEUE_ISSUE}/comments" -F per_page=100 --jq '.[] | {id, body, user: (.user.login // "")}' > "${list_raw}" 2>/dev/null; then
		log "held_list outcome=failed reason=comments_unavailable entries=0 rejected=0 issue=${QUEUE_ISSUE}"
		return 1
	fi
	if ! list_counts="$(python3 -I -B -c '
import json, os, sys, time
gate_py, raw_path, out_path, creator, login = sys.argv[1:6]
sys.path.insert(0, os.path.dirname(os.path.abspath(gate_py)))
import issue_dedup_gate as gate
entries, rejected, now = [], 0, time.time()
with open(raw_path, encoding="utf-8") as handle:
	for line in handle:
		line = line.strip()
		if not line:
			continue
		try:
			item = json.loads(line)
		except ValueError:
			continue
		for comment in (item if isinstance(item, list) else [item]):
			if not isinstance(comment, dict) or not isinstance(comment.get("body"), str):
				continue
			if "issue-dedup-gate:held:v1" not in comment["body"]:
				continue
			lines = [text.strip() for text in comment["body"].splitlines() if text.strip()]
			last = lines[-1] if lines else ""
			parsed = gate.parse_held_marker(last) if last.startswith("<!-- issue-dedup-gate:held:v1 ") and last.endswith(" -->") else None
			comment_id = comment.get("id")
			author = comment.get("user")
			author = (author.get("login") or "") if isinstance(author, dict) else author
			if not isinstance(author, str) or author.lower() != login.lower():
				rejected += 1
				continue
			if parsed is None or parsed["creator"] != creator or not isinstance(comment_id, int) or isinstance(comment_id, bool) or comment_id <= 0:
				rejected += 1
				continue
			held = gate.parse_iso(parsed["first_held_at"]) or now
			entries.append({"comment_id": comment_id, "key": parsed["key"], "first_held_at": parsed["first_held_at"],
				"attempts": parsed["attempts"], "payload": parsed["payload"], "age_seconds": max(int(now - held), 0)})
entries.sort(key=lambda entry: (-entry["age_seconds"], entry["comment_id"]))
descriptor = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
	json.dump(entries, handle)
print(f"entries={len(entries)} rejected={rejected}")
' "${GATE_PY}" "${list_raw}" "${list_out}" "${HELD_CREATOR}" "${LOGIN}" 2>/dev/null)"; then
		log "held_list outcome=failed reason=parse_failed entries=0 rejected=0 issue=${QUEUE_ISSUE}"
		return 1
	fi
	log "held_list outcome=ok ${list_counts} issue=${QUEUE_ISSUE}"
}

_held_report_upsert()
{
	local up_key="$1" up_payload="$2" up_list="${WORK_DIR}/held_upsert_list.json" up_body="${WORK_DIR}/held_body.md"
	local up_existing="" up_id="" up_first="" up_attempts=1 up_method="POST" up_path="" up_outcome="posted"
	if ! [[ "${up_key}" =~ ^[0-9a-f]{64}$ ]] || [ ! -s "${up_payload}" ]; then
		log "held_upsert outcome=failed reason=invalid_input"
		return 1
	fi
	if [ -z "${AI_COMMENT_SIGNING_SECRET:-}" ]; then
		log "held_upsert outcome=failed reason=no_signing_secret key=${up_key}"
		return 1
	fi
	if ! _held_report_queue_issue; then
		log "held_upsert outcome=failed reason=no_queue_issue key=${up_key}"
		return 1
	fi
	if ! _held_report_list "${up_list}"; then
		log "held_upsert outcome=failed reason=list_failed key=${up_key} issue=${QUEUE_ISSUE}"
		return 1
	fi
	up_existing="$(jq -c --arg key "${up_key}" '[.[] | select(.key == $key)] | first // empty' "${up_list}" 2>/dev/null || true)"
	if [ -n "${up_existing}" ]; then
		up_id="$(jq -r '.comment_id' <<< "${up_existing}")"
		up_first="$(jq -r '.first_held_at' <<< "${up_existing}")"
		up_attempts="$(jq -r '.attempts' <<< "${up_existing}")"
		up_attempts=$(( 10#${up_attempts} + 1 ))
		up_method="PATCH"
		up_path="repos/${SELF_REPO}/issues/comments/${up_id}"
		up_outcome="updated"
	else
		up_first="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
		up_path="repos/${SELF_REPO}/issues/${QUEUE_ISSUE}/comments"
	fi
	if ! python3 -I -B -c '
import os, sys
gate_py, creator, key, first, attempts, payload_path, out_path = sys.argv[1:8]
sys.path.insert(0, os.path.dirname(os.path.abspath(gate_py)))
import issue_dedup_gate as gate
with open(payload_path, encoding="utf-8") as handle:
	payload = handle.read()
marker = gate.held_marker(creator, key, first, int(attempts), payload)
text = ("Held heal report: the duplicate-issue gate could not decide, so the heal intake replays this report hourly "
	"(`scripts/workflow_failure_heal_queue.sh held-replay`). Automation state; leave this comment alone.\n\n" + marker + "\n")
descriptor = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
	handle.write(text)
' "${GATE_PY}" "${HELD_CREATOR}" "${up_key}" "${up_first}" "${up_attempts}" "${up_payload}" "${up_body}" 2>/dev/null; then
		log "held_upsert outcome=failed reason=render_failed key=${up_key} issue=${QUEUE_ISSUE}"
		return 1
	fi
	if ! gh_retry gh api --method "${up_method}" "${up_path}" -F body=@"${up_body}" >/dev/null 2>&1; then
		log "held_upsert outcome=failed reason=write_failed key=${up_key} issue=${QUEUE_ISSUE}"
		return 1
	fi
	log "held_upsert outcome=${up_outcome} key=${up_key} attempts=${up_attempts} first_held_at=${up_first} issue=${QUEUE_ISSUE}"
}

_held_report_delete()
{
	local del_id="$1"
	[[ "${del_id}" =~ ^[1-9][0-9]{0,19}$ ]] || return 1
	gh_retry gh api --method DELETE "repos/${SELF_REPO}/issues/comments/${del_id}" >/dev/null 2>&1
}

_held_report_replay()
{
	local rp_list="${WORK_DIR}/held_replay_list.json" rp_root rp_count rp_index=0 rp_max_hours rp_drop_seconds rp_queue_waited rp_transient_skip_re
	local rp_key rp_first rp_id rp_age rp_dir rp_rc rp_outcome rp_transient_skip
	# Replays run only inside this job's own queue ticket: without one (queue
	# off, or acquire never posted a ticket) nothing bounds them by the lease,
	# and with the queue off recovery-scan shares the intake's concurrency
	# group, so the reports stay held for a later tick (no API call is made).
	if [ "${ENABLED,,}" = "false" ] || ! [[ "${HEAL_INTAKE_QUEUE_TICKET_EPOCH:-}" =~ ^[0-9]{1,12}$ ]]; then
		log "held_replay outcome=deferred reason=no_queue_ticket queue_enabled=${ENABLED,,}"
		return 0
	fi
	if ! _held_report_queue_issue; then
		log "held_replay outcome=failed reason=no_queue_issue"
		return 1
	fi
	_held_report_list "${rp_list}" || return 1
	rp_count="$(jq 'length' "${rp_list}" 2>/dev/null || echo 0)"
	# Whole hours; a fractional or invalid value uses the default of 6.
	rp_max_hours="$(_seconds_or_default "${ISSUE_DEDUP_GATE_MAX_HOLD_HOURS:-}" 6)"
	[ "${rp_max_hours}" -gt 0 ] || rp_max_hours=6
	rp_drop_seconds=$(( (rp_max_hours + 24) * 3600 ))
	rp_queue_waited="$(_seconds_or_default "${HEAL_INTAKE_QUEUE_WAITED_SECONDS:-}" 0)"
	rp_root="${RUNTIME_DIR:-${WORK_DIR}}/held-replay"
	# Temporary intake skips: a later tick can decide differently. Permanent
	# provenance rejections (the run no longer failed, not a default-branch
	# push, ...) are final and take the delete path below. The provenance
	# details kept are the GitHub read failures of the verifier
	# (scripts/workflow_failure_heal.py verify_run_provenance): the `user`
	# read, the comments read and the current run's lookup. `no_verified_runs`
	# also covers the permanent all-`not_failed` case, so it is kept only when
	# the replay logged a `run_lookup_failed` rejection for one of its runs.
	rp_transient_skip_re='^WORKFLOW_HEAL skip reason=(budget_exhausted|provider_unavailable|scope_unavailable_no_runs|claude_capacity|claude_capacity_wait)( |$)|^WORKFLOW_HEAL skip reason=provenance_rejected .* detail=(current_run_jobs_unavailable|verifier_error|identity_unavailable|comments_unavailable|current_run_rejected:run_lookup_failed)$'
	mkdir -p "${rp_root}" && chmod 700 "${rp_root}" 2>/dev/null || true
	while [ "${rp_index}" -lt "${rp_count}" ] && [ "${rp_index}" -lt "${HELD_REPLAY_MAX_PER_RUN}" ]; do
		# A waiting intake treats a ticket older than LEASE_SECONDS as stale and
		# proceeds, so a replay starts only while one more worst-case replay
		# (HELD_REPLAY_BUDGET_SECONDS plus the 60-second kill grace of `timeout -k 60`)
		# still ends inside the lease; the rest stay
		# held for the next tick.
		if [[ "${HEAL_INTAKE_QUEUE_TICKET_EPOCH:-}" =~ ^[0-9]{1,12}$ ]] \
			&& [ $(( $(date +%s) - HEAL_INTAKE_QUEUE_TICKET_EPOCH + HELD_REPLAY_BUDGET_SECONDS + 60 )) -gt "${LEASE_SECONDS}" ]; then
			log "held_replay outcome=deferred reason=lease_budget entries_left=$((rp_count - rp_index)) issue=${QUEUE_ISSUE}"
			break
		fi
		rp_key="$(jq -r --argjson i "${rp_index}" '.[$i].key' "${rp_list}")"
		rp_first="$(jq -r --argjson i "${rp_index}" '.[$i].first_held_at' "${rp_list}")"
		rp_id="$(jq -r --argjson i "${rp_index}" '.[$i].comment_id' "${rp_list}")"
		rp_age="$(jq -r --argjson i "${rp_index}" '.[$i].age_seconds' "${rp_list}")"
		rp_age="$(_seconds_or_default "${rp_age}" 0)"
		rp_dir="${rp_root}/held-${rp_index}"
		rp_index=$((rp_index + 1))
		mkdir -p "${rp_dir}/runtime" && chmod 700 "${rp_dir}" 2>/dev/null || true
		( umask 077; jq -j --argjson i "$((rp_index - 1))" '.[$i].payload' "${rp_list}" > "${rp_dir}/payload_raw.json" )
		rp_rc=0
		env -u WORKFLOW_HEAL_REPORT_IDENTITY_STATE -u WORKFLOW_HEAL_REPORT_IDENTITY_FILE \
			RUNTIME_DIR="${rp_dir}/runtime" WORKFLOW_HEAL_PAYLOAD_FILE="${rp_dir}/payload_raw.json" \
			WORKFLOW_HEAL_REPORT_ORIGIN=workflow_dispatch HEAL_INTAKE_QUEUE_ISSUE="${QUEUE_ISSUE}" \
			HEAL_INTAKE_QUEUE_WAITED_SECONDS="$((rp_age + rp_queue_waited + HELD_REPLAY_PRE_HOLD_CREDIT_SECONDS))" \
			ISSUE_DEDUP_GATE_HELD_KEY="${rp_key}" ISSUE_DEDUP_GATE_HELD_FIRST_AT="${rp_first}" \
			timeout -k 60 "${HELD_REPLAY_BUDGET_SECONDS}" bash "${HELD_INTAKE_SCRIPT}" < /dev/null > "${rp_dir}/intake.log" 2>&1 || rp_rc=$?
		cat "${rp_dir}/intake.log"
		rp_transient_skip=false
		if grep -qE "${rp_transient_skip_re}" "${rp_dir}/intake.log" \
			|| { grep -qE '^WORKFLOW_HEAL skip reason=provenance_rejected .* detail=no_verified_runs$' "${rp_dir}/intake.log" \
				&& grep -qE '^WORKFLOW_HEAL provenance_rejected .* reason=run_lookup_failed$' "${rp_dir}/intake.log"; }; then
			rp_transient_skip=true
		fi
		if grep -qE '^WORKFLOW_HEAL report_auth=rejected( |$)' "${rp_dir}/intake.log"; then
			rp_outcome="dropped"
			_held_report_delete "${rp_id}" || rp_outcome="drop_failed"
			tg_send_msg "Heal intake dropped held report ${rp_key} (first held ${rp_first}): its replay was rejected by the report checks, so no heal issue was opened."$'\n'"Run: ${RUN_URL}" "WARNING" >/dev/null 2>&1 || true
		elif grep -qE "^WORKFLOW_HEAL dedup_gate creator=heal_intake fp=${rp_key} decision=hold outcome=held( |$)" "${rp_dir}/intake.log"; then
			rp_outcome="kept"
		elif [ "${rp_transient_skip}" = "true" ] && [ "${rp_age}" -lt "${rp_drop_seconds}" ]; then
			# A temporary skip is not a final decision: keep the report for the
			# next tick, as the recovery scan defers these (never drop a report).
			rp_outcome="kept_transient_skip"
		elif [ "${rp_rc}" -eq 0 ] && [ "${rp_transient_skip}" != "true" ]; then
			rp_outcome="deleted"
			_held_report_delete "${rp_id}" || rp_outcome="delete_failed"
		elif [ "${rp_age}" -ge "${rp_drop_seconds}" ]; then
			rp_outcome="dropped"
			_held_report_delete "${rp_id}" || rp_outcome="drop_failed"
			tg_send_msg "Heal intake dropped held report ${rp_key} (first held ${rp_first}): its replay kept failing for more than $((rp_max_hours + 24))h, so no heal issue was opened."$'\n'"Run: ${RUN_URL}" "WARNING" >/dev/null 2>&1 || true
		else
			rp_outcome="kept"
		fi
		log "held_replay key=${rp_key} rc=${rp_rc} age_seconds=${rp_age} outcome=${rp_outcome} issue=${QUEUE_ISSUE}"
	done
	log "held_replay_done entries=${rp_count} replayed=${rp_index} issue=${QUEUE_ISSUE}"
	return 0
}

if [[ "${MODE}" == held-* ]]; then
	shift
	HELD_CREATOR="heal_intake"
	HELD_REPLAY_MAX_PER_RUN=2
	# Worst case of one replayed intake: 45 minutes of work, 26 of reproduction
	# and 12 of the duplicate-issue gate.
	HELD_REPLAY_BUDGET_SECONDS=4980
	# The held report already passed the freshness checks before it was held,
	# but the time the original intake spent before the hold (its queue wait,
	# diagnosis and gate run) is not in first_held_at. Credit it as one intake
	# job budget (168 minutes) so a replayed engine_fallback / release_blocker
	# reporter run is not rejected as run_stale on every tick.
	HELD_REPLAY_PRE_HOLD_CREDIT_SECONDS=10080
	GATE_PY="${script_dir}/issue_dedup_gate.py"
	HELD_INTAKE_SCRIPT="${script_dir}/workflow_failure_heal_intake.sh"
	WORK_DIR="$(mktemp -d "${RUNNER_TEMP:-/tmp}/heal-held-XXXXXXXX" 2>/dev/null || mktemp -d)"
	chmod 700 "${WORK_DIR}" 2>/dev/null || true
	trap 'rm -rf -- "${WORK_DIR}" 2>/dev/null || true' EXIT
	QUEUE_ISSUE=""
	LOGIN=""
	HELD_ARG_KEY=""
	HELD_ARG_PAYLOAD_FILE=""
	HELD_ARG_COMMENT_ID=""
	HELD_ARG_OUT=""
	while [ "$#" -gt 0 ]; do
		if [ "$#" -lt 2 ]; then
			log "${MODE//-/_} outcome=failed reason=invalid_argument"
			exit 1
		fi
		case "$1" in
			--key) HELD_ARG_KEY="$2" ;;
			--payload-file) HELD_ARG_PAYLOAD_FILE="$2" ;;
			--comment-id) HELD_ARG_COMMENT_ID="$2" ;;
			--out) HELD_ARG_OUT="$2" ;;
			*)
				log "${MODE//-/_} outcome=failed reason=invalid_argument"
				exit 1
				;;
		esac
		shift 2
	done
	if [ ! -f "${GATE_PY}" ]; then
		log "${MODE//-/_} outcome=failed reason=gate_absent"
		exit 1
	fi
	case "${MODE}" in
		held-upsert)
			_held_report_upsert "${HELD_ARG_KEY}" "${HELD_ARG_PAYLOAD_FILE}" || exit 1
			;;
		held-list)
			if ! _held_report_queue_issue; then
				log "held_list outcome=failed reason=no_queue_issue entries=0 rejected=0"
				exit 1
			fi
			_held_report_list "${HELD_ARG_OUT:-${WORK_DIR}/held_list.json}" || exit 1
			;;
		held-delete)
			if ! _held_report_delete "${HELD_ARG_COMMENT_ID}"; then
				log "held_delete outcome=failed comment=${HELD_ARG_COMMENT_ID//[^0-9]/}"
				exit 1
			fi
			log "held_delete outcome=deleted comment=${HELD_ARG_COMMENT_ID}"
			;;
		held-replay)
			_held_report_replay || exit 1
			;;
	esac
	exit 0
fi

# --- acquire -------------------------------------------------------------------

START_EPOCH="$(date +%s)"
WORK_DIR="$(mktemp -d "${RUNNER_TEMP:-/tmp}/heal-intake-queue-XXXXXXXX" 2>/dev/null || mktemp -d)"
QUEUE_ISSUE=""
TICKET_ID=""

_waited()
{
	echo "$(( $(date +%s) - START_EPOCH ))"
}

# Proceed without the queue; never drop the report.
_unlocked()
{
	local reason="$1" waited
	waited="$(_waited)"
	_env_out HEAL_INTAKE_QUEUE_WAITED_SECONDS "${waited}"
	log "outcome=unlocked reason=${reason} job=${JOB} run=${RUN_ID:-none} issue=${QUEUE_ISSUE:-none} ticket=${TICKET_ID:-none} waited_seconds=${waited}"
	echo "::warning::Heal intake queue unavailable (${reason}); this run proceeds without waiting for its turn."
	tg_send_msg "Heal intake queue unavailable (${reason}) for ${JOB} run ${RUN_ID:-unknown}; it proceeds without waiting for its turn, so two intakes may decide at once."$'\n'"Run: ${RUN_URL}" "WARNING" >/dev/null 2>&1 || true
	rm -rf -- "${WORK_DIR}" 2>/dev/null || true
	exit 0
}

if ! [[ "${SELF_REPO}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || ! [[ "${RUN_ID}" =~ ^[1-9][0-9]{0,19}$ ]] \
	|| { [ "${JOB}" != "intake" ] && [ "${JOB}" != "recovery-scan" ]; } || [ ! -f "${HEAL_PY}" ]; then
	JOB="$(printf '%s' "${JOB}" | tr -cd 'a-z-' | head -c 20)"
	_unlocked missing_context
fi

LOGIN="$(gh_retry gh api --method GET user --jq .login 2>/dev/null | tr -d '[:space:]')"
[[ "${LOGIN}" =~ ^[A-Za-z0-9][A-Za-z0-9-]{0,38}(\[bot\])?$ ]] || _unlocked identity_unavailable

QUEUE_ISSUE="$(_find_queue_issue)" || _unlocked issue_list_failed
if [ -z "${QUEUE_ISSUE}" ]; then
	ensure_label_exists "${QUEUE_LABEL}" "${SELF_REPO}" || true
	QUEUE_BODY="Queue for the Workflow Failure Heal Intake (\`scripts/workflow_failure_heal_queue.sh\`, automation). Each intake run posts a ticket comment here, waits until it is the oldest live ticket, and deletes it when it finishes. Leave this issue open; when none is open, the next run opens a new one."
	CREATED_URL="$(gh_retry gh issue create --repo "${SELF_REPO}" --title "Heal intake queue (automation)" --body "${QUEUE_BODY}" --label "${QUEUE_LABEL}" 2>/dev/null || true)"
	CREATED_URL="${CREATED_URL%%[[:space:]]*}"
	CREATED_NUMBER=""
	if [[ "${CREATED_URL}" =~ /issues/([1-9][0-9]*)$ ]]; then
		CREATED_NUMBER="${BASH_REMATCH[1]}"
	fi
	[ -n "${CREATED_NUMBER}" ] || _unlocked issue_create_failed
	# Another run may have opened one at the same time: everyone uses the
	# lowest number, and the loser closes its own. A failed re-list proceeds
	# unlocked rather than silently queueing on what may be a second issue.
	QUEUE_ISSUE="$(_find_queue_issue)" || _unlocked issue_list_failed
	[ -n "${QUEUE_ISSUE}" ] || QUEUE_ISSUE="${CREATED_NUMBER}"
	if [ "${QUEUE_ISSUE}" != "${CREATED_NUMBER}" ]; then
		gh_retry gh issue close "${CREATED_NUMBER}" --repo "${SELF_REPO}" --reason "not planned" --comment "Duplicate of #${QUEUE_ISSUE} (opened at the same time)." >/dev/null 2>&1 || true
		log "issue_created issue=${CREATED_NUMBER} outcome=duplicate_closed using=${QUEUE_ISSUE}"
	else
		log "issue_created issue=${QUEUE_ISSUE}"
	fi
fi
[[ "${QUEUE_ISSUE}" =~ ^[1-9][0-9]*$ ]] || _unlocked issue_list_failed

TICKET_BODY="$(python3 -I -B "${HEAL_PY}" heal-queue ticket --run-id "${RUN_ID}" --attempt "${RUN_ATTEMPT}" --job "${JOB}" 2>/dev/null)" || _unlocked ticket_render_failed
# gh_retry makes one attempt for a POST create, so retry here. A post whose
# response was lost leaves an earlier ticket of this run, which the position
# rules treat as stale and delete.
TICKET_ID=""
for _ticket_post_try in 1 2 3; do
	TICKET_ID="$(gh_retry gh api --method POST "repos/${SELF_REPO}/issues/${QUEUE_ISSUE}/comments" -f body="${TICKET_BODY}" --jq .id 2>/dev/null | tr -d '[:space:]')"
	[[ "${TICKET_ID}" =~ ^[1-9][0-9]{0,19}$ ]] && break
	TICKET_ID=""
	[ "${_ticket_post_try}" -ge 3 ] || sleep "${POLL_SECONDS}"
done
[ -n "${TICKET_ID}" ] || _unlocked ticket_post_failed
# Exported before the wait, so a cancelled run's release step still deletes it.
_env_out HEAL_INTAKE_QUEUE_ISSUE "${QUEUE_ISSUE}"
_env_out HEAL_INTAKE_QUEUE_TICKET_ID "${TICKET_ID}"
# When the ticket was taken (at or before its creation), so held-replay can
# stop before the ticket outlives LEASE_SECONDS.
_env_out HEAL_INTAKE_QUEUE_TICKET_EPOCH "${START_EPOCH}"
log "enqueued issue=${QUEUE_ISSUE} ticket=${TICKET_ID} job=${JOB} run=${RUN_ID} attempt=${RUN_ATTEMPT}"

COMMENTS_FILE="${WORK_DIR}/queue_comments.json"
RUNS_FILE="${WORK_DIR}/holder_runs.json"
DECISION_FILE="${WORK_DIR}/queue_position.json"
printf '{}\n' > "${RUNS_FILE}"
READ_FAILURES=0
LAST_STATE=""
declare -A HOLDER_CHECKED_AT=()

# The poll interval grows with the wait (to at most three times
# HEAL_INTAKE_QUEUE_POLL_SECONDS), so a long queue does not spend the shared
# GH_PAT budget at the full rate.
_poll_delay()
{
	local delay=$(( POLL_SECONDS + $(_waited) / 120 ))
	[ "${delay}" -le $(( POLL_SECONDS * 3 )) ] || delay=$(( POLL_SECONDS * 3 ))
	echo "${delay}"
}

while :; do
	# Checked first, so no path back to the top of the loop can skip it.
	if [ "$(_waited)" -ge "${MAX_WAIT_SECONDS}" ]; then
		_unlocked max_wait
	fi
	if ! gh_retry gh_read --same-repo-only api --method GET --paginate --slurp "repos/${SELF_REPO}/issues/${QUEUE_ISSUE}/comments?per_page=100" > "${COMMENTS_FILE}" 2> >(grep -a '^GH_READ_FALLBACK ' >&2 || true); then
		READ_FAILURES=$((READ_FAILURES + 1))
		[ "${READ_FAILURES}" -lt 3 ] || _unlocked comments_unavailable
		sleep "$(_poll_delay)"
		continue
	fi
	READ_FAILURES=0
	if ! python3 -I -B "${HEAL_PY}" heal-queue position --comments-json "${COMMENTS_FILE}" --ticket-id "${TICKET_ID}" --login "${LOGIN}" \
		--lease-seconds "${LEASE_SECONDS}" --runs-json "${RUNS_FILE}" > "${DECISION_FILE}" 2>/dev/null \
		|| ! jq -e '(.status | type == "string") and (.stale | type == "array")' "${DECISION_FILE}" >/dev/null 2>&1; then
		_unlocked position_failed
	fi
	while IFS= read -r stale_id; do
		[[ "${stale_id}" =~ ^[1-9][0-9]{0,19}$ ]] || continue
		if gh_retry gh api --method DELETE "repos/${SELF_REPO}/issues/comments/${stale_id}" >/dev/null 2>&1; then
			log "stale_ticket_removed ticket=${stale_id} issue=${QUEUE_ISSUE}"
		fi
	done < <(jq -r '.stale[]' "${DECISION_FILE}")
	STATUS="$(jq -r '.status' "${DECISION_FILE}")"
	case "${STATUS}" in
		go)
			WAITED="$(_waited)"
			_env_out HEAL_INTAKE_QUEUE_WAITED_SECONDS "${WAITED}"
			log "acquired issue=${QUEUE_ISSUE} ticket=${TICKET_ID} job=${JOB} run=${RUN_ID} waited_seconds=${WAITED}"
			rm -rf -- "${WORK_DIR}" 2>/dev/null || true
			exit 0
			;;
		lost)
			_unlocked ticket_lost
			;;
	esac
	HOLDER_RUN="$(jq -r '.holder.run_id // ""' "${DECISION_FILE}")"
	POSITION="$(jq -r '.position // 0' "${DECISION_FILE}")"
	NOW_EPOCH="$(date +%s)"
	if [[ "${HOLDER_RUN}" =~ ^[1-9][0-9]{0,19}$ ]] \
		&& [ $((NOW_EPOCH - ${HOLDER_CHECKED_AT[${HOLDER_RUN}]:-0})) -ge "${HOLDER_CHECK_SECONDS}" ]; then
		HOLDER_CHECKED_AT[${HOLDER_RUN}]="${NOW_EPOCH}"
		HOLDER_RUN_FILE="${WORK_DIR}/holder_run.json"
		if gh_retry gh_read --same-repo-only api --method GET "repos/${SELF_REPO}/actions/runs/${HOLDER_RUN}" > "${HOLDER_RUN_FILE}" 2> >(grep -a '^GH_READ_FALLBACK ' >&2 || true) \
			&& jq -e 'type == "object"' "${HOLDER_RUN_FILE}" >/dev/null 2>&1; then
			jq --arg id "${HOLDER_RUN}" --slurpfile run "${HOLDER_RUN_FILE}" '. + {($id): {status: ($run[0].status // ""), run_attempt: ($run[0].run_attempt // 0)}}' \
				"${RUNS_FILE}" > "${RUNS_FILE}.tmp" && mv "${RUNS_FILE}.tmp" "${RUNS_FILE}"
			if jq -e --arg id "${HOLDER_RUN}" --argjson attempt "$(jq -r '.holder.attempt // 0' "${DECISION_FILE}")" \
				'.[$id].status == "completed" or (.[$id].run_attempt > $attempt)' "${RUNS_FILE}" >/dev/null 2>&1; then
				# The holder is gone: re-read the queue now instead of after a poll.
				continue
			fi
		fi
	fi
	STATE="${POSITION}:${HOLDER_RUN}"
	if [ "${STATE}" != "${LAST_STATE}" ]; then
		log "waiting issue=${QUEUE_ISSUE} ticket=${TICKET_ID} position=${POSITION} holder_run=${HOLDER_RUN:-none} job=${JOB} run=${RUN_ID} waited_seconds=$(_waited)"
		LAST_STATE="${STATE}"
	fi
	sleep "$(_poll_delay)"
done
