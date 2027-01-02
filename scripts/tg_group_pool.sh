#!/usr/bin/env bash
# tg_group_pool.sh — run the Telegram group hourly / daily / weekly analysis
# and emit validated proposals (issue #10889, Refs
# shubhodeep1/tele-funtoken-msg-scoring#6092). The run step of
# .github/workflows/tg_group_pool.yml; the scripts/cs_investigate.sh pattern
# without the hub and photo fetch.
#
# Flow:
#   1. Validate the inputs (invalid inputs: ::error::, exit 2, no output).
#   2. Run the TG_GROUP_POOL engine role read-only (claude_run_selected, codex
#      fallback). The agent replies with either {"bridge_requests":[...]} or
#      {"proposals":[...]}. Each request is checked by
#      `tg_group_pool.py prepare-request` (target fun-tele-msg-scoring-mongo,
#      integer `limit` clamped to the row limit; a refused request is not sent
#      and the agent sees the refusal next round), then sent from this runner
#      by scripts/cs_bridge_query.sh. Results are added to the next round's
#      prompt as untrusted data. At most TG_MAX_ROUNDS (3) query rounds.
#   3. Validate the proposals (`tg_group_pool.py validate`: invalid items are
#      dropped, ids assigned by the runner) and write `proposals=<compact JSON
#      array>` (one line) to $GITHUB_OUTPUT.
#
# After the inputs are valid the script always exits 0: any failure emits
# `proposals=[]` with a reason in the log. An unreadable reply (reason
# not_json, bad_reply or bad_requests; issue #12084) also prints a
# `::warning::` and writes `unreadable_reason=<token>` and `alert_day=<UTC day>`
# to $GITHUB_OUTPUT; the outcome stays `empty`. A not_json reply logs its shape
# (`TG_GROUP_POOL_REPLY_SHAPE`, fixed tokens and integers only).
#
# `tg_group_pool.sh alert` (issue #12084) is the workflow's later alert step:
# normally one Telegram WARNING through scripts/tg_helpers.sh tg_send_msg per
# caller per UTC day (two caller runs that overlap before the first saves the
# day marker can each send one; the Actions cache has no atomic claim). Reads TG_POOL_UNREADABLE_REASON (re-checked against the allowlist),
# TG_POOL_ALERTED_TODAY (`true` when today's cache marker exists, default
# false), TG_POOL_CADENCE, TG_POOL_ALERT_MARKER_DIR (default
# ${RUNNER_TEMP:-/tmp}/tg-group-pool-alert-day) and TG_BOT_SECRET /
# TG_ADMIN_CHAT_ID / ALERT_MSG_LEVEL (tg_helpers.sh). Writes the day marker and
# `alerted=true` only after a delivered send. Always exits 0; logs
# `TG_GROUP_POOL_ALERT outcome=<sent|not_delivered|skipped> reason=<token>`.
#
# Environment (every value has a default except TARGET_DIR):
#   TG_POOL_CADENCE, TG_POOL_RUN_ID     workflow inputs
#   TG_GROUP_POOL_ENGINE_TIMEOUT_SECS   wall-clock cap per engine round (default 420, at least 60)
#   TG_GROUP_POOL_RUN_DEADLINE_SECS     cap on the whole run from script start (default 1320,
#                                       at least 60, at most 1560), inside the job's 30-minute timeout
#   TG_GROUP_POOL_BRIDGE_ROW_LIMIT      row limit per bridge request (default 200, clamped to 1..500)
#   TG_GROUP_POOL_MODEL                 codex model (default openai/gpt-6-sol)
#   CS_BRIDGE_URL                       passed to cs_bridge_query.sh (its default when empty)
#   TARGET_DIR                          read-only checkout the agent reads (required)
#   CLAUDE_ENGINE_SUPPORT_DIR           staged engine support root (ai_engine.sh)
#   RUNTIME_DIR                         scratch directory (default ${RUNNER_TEMP:-/tmp}/tg-group-pool)
#
# Log lines: `TG_GROUP_POOL run_id= cadence= round= outcome= reason= kept= dropped=`.
# Per kind with items dropped by `validate` (issue #12915): `TG_GROUP_POOL_DROP
# kind= reason=<shape_mismatch|excluded_entry> count= seen=`; when every item of a
# kind that reached the shape check was dropped for shape, tg_emit prints a
# `::warning::` and adds a `- shape:` line to the step summary.
# Per engine round (stderr): `TG_GROUP_POOL_ENGINE round= rc= engine= stderr_lines=`.
# Proposal content and bridge data are never logged (user IDs, message text).

set -uo pipefail

TG_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TG_MAX_ROUNDS=3
TG_BRIDGE_RESULT_MAX_BYTES=16384

# shellcheck source=scripts/cs_bridge_query.sh
source "${TG_SCRIPT_DIR}/cs_bridge_query.sh"

tg_py()
{
	python3 -I -B "${TG_SCRIPT_DIR}/tg_group_pool.py" "$@"
}

# Final-round reasons that mean the agent reply could not be read (issue #12084).
readonly TG_UNREADABLE_REASONS="not_json bad_reply bad_requests"

tg_is_unreadable_reason()
{
	case " ${TG_UNREADABLE_REASONS} " in *" $1 "*) [ -n "$1" ] ;; *) return 1 ;; esac
}

# tg_alert_unreadable — the `alert` mode (issue #12084). Builds the message from
# runner values only (never reply text) and always returns 0.
tg_alert_unreadable()
{
	local reason="${TG_POOL_UNREADABLE_REASON:-}" alerted_today cadence_token repo run_url msg msg_id
	local marker_dir="${TG_POOL_ALERT_MARKER_DIR:-${RUNNER_TEMP:-/tmp}/tg-group-pool-alert-day}"
	if [[ ! "${reason}" =~ ^[a-z_]{1,40}$ ]] || ! tg_is_unreadable_reason "${reason}"; then
		echo "TG_GROUP_POOL_ALERT outcome=skipped reason=invalid_reason"
		return 0
	fi
	alerted_today="$(printf '%s' "${TG_POOL_ALERTED_TODAY:-false}" | tr '[:upper:]' '[:lower:]')"
	if [ "${alerted_today}" = "true" ]; then
		echo "TG_GROUP_POOL_ALERT outcome=skipped reason=already_sent_today"
		return 0
	fi
	if [ ! -f "${TG_SCRIPT_DIR}/tg_helpers.sh" ] || [ -L "${TG_SCRIPT_DIR}/tg_helpers.sh" ]; then
		echo "TG_GROUP_POOL_ALERT outcome=skipped reason=helpers_missing"
		return 0
	fi
	# shellcheck source=scripts/tg_helpers.sh
	# shellcheck disable=SC1091
	if ! source "${TG_SCRIPT_DIR}/tg_helpers.sh" || ! type tg_alert_configured >/dev/null 2>&1 || ! type tg_send_msg >/dev/null 2>&1; then
		echo "TG_GROUP_POOL_ALERT outcome=skipped reason=helpers_missing"
		return 0
	fi
	if ! tg_alert_configured WARNING; then
		echo "TG_GROUP_POOL_ALERT outcome=skipped reason=telegram_unconfigured"
		return 0
	fi
	repo="$(printf '%s' "${GITHUB_REPOSITORY:-unknown}" | tr -cd 'A-Za-z0-9._/-' | head -c 200)"
	[ -n "${repo}" ] || repo="unknown"
	case "${TG_POOL_CADENCE:-}" in hourly|daily|weekly) cadence_token="${TG_POOL_CADENCE}" ;; *) cadence_token="unknown" ;; esac
	run_url="unknown"
	if [[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]{1,20}$ ]]; then
		run_url="$(printf '%s' "${GITHUB_SERVER_URL:-https://github.com}" | tr -cd 'A-Za-z0-9.:/-' | head -c 100)/${repo}/actions/runs/${GITHUB_RUN_ID}"
	fi
	msg="Telegram group pool in ${repo} could not read the agent reply (${cadence_token} run, reason=${reason}). No proposals were sent. Further unreadable runs today are not alerted. Run: ${run_url}"
	# Telegram only, never the alert inbox: the message names the (possibly
	# private) consumer repository, and in route mode an empty id from
	# tg_send_msg would mean either "captured" or "capture and Telegram both
	# failed" (scripts/tg_helpers.sh _tg_send_msg_routed). With the opt-out
	# (scripts/alert_inbox_capture.sh alert_inbox_mode) an empty id always
	# means not delivered.
	export ALERT_INBOX_CAPTURE_OPT_OUT=true
	msg_id="$(tg_send_msg "${msg}" WARNING)" || msg_id=""
	if [ -z "${msg_id}" ]; then
		# No marker: a later unreadable run the same day retries the send.
		echo "TG_GROUP_POOL_ALERT outcome=not_delivered reason=${reason}"
		return 0
	fi
	# The file gives the workflow's actions/cache/save step (path
	# ${runner.temp}/tg-group-pool-alert-day) content to save; it is not read back.
	if mkdir -p "${marker_dir}" 2>/dev/null; then
		date -u +%F > "${marker_dir}/day.txt" 2>/dev/null || true
	fi
	if [ -n "${GITHUB_OUTPUT:-}" ]; then
		echo "alerted=true" >> "${GITHUB_OUTPUT}" 2>/dev/null || true
	fi
	echo "TG_GROUP_POOL_ALERT outcome=sent reason=${reason}"
	return 0
}

if [ "${1:-}" = "alert" ]; then
	tg_alert_unreadable
	exit 0
fi

cadence="${TG_POOL_CADENCE:-}"
run_id="${TG_POOL_RUN_ID:-}"

# --- 1. inputs ----------------------------------------------------------------

case "${cadence}" in hourly|daily|weekly) ;; *) echo "::error::tg_group_pool: cadence must be hourly, daily or weekly."; exit 2 ;; esac
if [[ ! "${run_id}" =~ ^[A-Za-z0-9._:-]{1,128}$ ]]; then
	echo "::error::tg_group_pool: run_id is invalid."
	exit 2
fi

row_limit="${TG_GROUP_POOL_BRIDGE_ROW_LIMIT:-200}"
if [[ "${row_limit}" =~ ^[0-9]{1,6}$ ]]; then
	row_limit=$((10#${row_limit}))
	[ "${row_limit}" -ge 1 ] || row_limit=1
	[ "${row_limit}" -le 500 ] || row_limit=500
else
	row_limit=200
fi

runtime="${RUNTIME_DIR:-${RUNNER_TEMP:-/tmp}/tg-group-pool}"
rm -rf -- "${runtime}"
mkdir -p "${runtime}/results" || exit 2
chmod 0700 "${runtime}"
trap 'rm -rf -- "${runtime}"' EXIT

round=0
# Engine of the latest round (set by tg_run_engine from runner-computed values).
tg_round_engine="unknown"
# Issue #12915: one runner-built sentence per kind whose items were all dropped
# for not matching the receiver shape; tg_emit warns and summarises them.
tg_shape_alerts=()

tg_log()
{
	echo "TG_GROUP_POOL run_id=${run_id} cadence=${cadence} round=${round} outcome=$1 reason=$2 kept=${3:-0} dropped=${4:-0}"
}

# tg_emit <proposals_json> <outcome> <reason> [kept] [dropped] — write the output and exit 0.
tg_emit()
{
	local proposals="$1" outcome="$2" reason="$3" kept="${4:-0}" dropped="${5:-0}"
	if [[ "${proposals}" == *$'\n'* ]] || [[ "${proposals}" != \[* ]]; then
		proposals="[]"
		outcome="empty"
		reason="output_unsafe"
		kept=0
	fi
	local unreadable=""
	if [ "${outcome}" = "empty" ] && tg_is_unreadable_reason "${reason}"; then
		unreadable="${reason}"
		# Issue #12084: an unreadable reply is not a quiet hour; make it visible.
		echo "::warning::tg_group_pool: the agent reply could not be read (reason=${unreadable}, round=${round}); this run proposes nothing."
	fi
	if [ -n "${GITHUB_OUTPUT:-}" ]; then
		printf 'proposals=%s\n' "${proposals}" >> "${GITHUB_OUTPUT}"
		if [ -n "${unreadable}" ]; then
			printf 'unreadable_reason=%s\nalert_day=%s\n' "${unreadable}" "$(date -u +%F)" >> "${GITHUB_OUTPUT}"
		fi
	fi
	local shape_alert
	for shape_alert in ${tg_shape_alerts[@]+"${tg_shape_alerts[@]}"}; do
		echo "::warning::tg_group_pool: ${shape_alert}"
	done
	if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
		printf '### Telegram group pool (%s)\n\n- outcome: `%s`\n- reason: `%s`\n- kept: %s\n- dropped: %s\n' \
			"${cadence}" "${outcome}" "${reason}" "${kept}" "${dropped}" >> "${GITHUB_STEP_SUMMARY}"
		for shape_alert in ${tg_shape_alerts[@]+"${tg_shape_alerts[@]}"}; do
			printf -- '- shape: %s\n' "${shape_alert}" >> "${GITHUB_STEP_SUMMARY}"
		done
		if [ -n "${unreadable}" ]; then
			printf -- '- unreadable reply: `%s`\n' "${unreadable}" >> "${GITHUB_STEP_SUMMARY}"
		fi
	fi
	tg_log "${outcome}" "${reason}" "${kept}" "${dropped}"
	exit 0
}

tg_empty()
{
	tg_emit "[]" empty "$1"
}

# --- 2. engine rounds ---------------------------------------------------------------

engine_root="${CLAUDE_ENGINE_SUPPORT_DIR:-}"
if [ -z "${engine_root}" ] || [ ! -f "${engine_root}/scripts/ai_engine.sh" ] || [ -L "${engine_root}/scripts/ai_engine.sh" ]; then
	tg_empty engine_support_missing
fi
if [ -z "${TARGET_DIR:-}" ] || [ ! -d "${TARGET_DIR}" ]; then
	tg_empty target_missing
fi
model="${TG_GROUP_POOL_MODEL:-openai/gpt-6-sol}"
[[ "${model}" =~ ^[a-zA-Z0-9/_.:-]+$ ]] || model="openai/gpt-6-sol"
# Wall-clock bounds: each engine round runs under `timeout` (exit 124, or 137
# after --kill-after), and no round or bridge request starts past the run
# deadline, so the job's 30-minute timeout never cancels the step before
# tg_emit writes the output.
engine_timeout="${TG_GROUP_POOL_ENGINE_TIMEOUT_SECS:-420}"
[[ "${engine_timeout}" =~ ^[0-9]{1,5}$ ]] && [ "$((10#${engine_timeout}))" -ge 60 ] || engine_timeout=420
engine_timeout=$((10#${engine_timeout}))
run_deadline="${TG_GROUP_POOL_RUN_DEADLINE_SECS:-1320}"
[[ "${run_deadline}" =~ ^[0-9]{1,5}$ ]] && [ "$((10#${run_deadline}))" -ge 60 ] || run_deadline=1320
run_deadline=$((10#${run_deadline}))
# Upper bound: the setup steps run inside the same 30-minute job timeout.
[ "${run_deadline}" -le 1560 ] || run_deadline=1560
round_timeout="${engine_timeout}"
# Set to 1 once any bridge request in this run returned exit code 0 and a
# body that counts as data (`tg_group_pool.py evidence`).
bridge_ok=0

tg_run_engine()
{
	local prompt="$1" out="$2" err="$3"
	# Created by the runner-written wrapper below just before the codex command
	# starts (direct codex selection or a Claude fallback), so the reported
	# engine never depends on stderr text the model can write.
	local codex_marker="${err%.err}.codex-ran"
	rm -f -- "${codex_marker}"
	(
		# The agent never gets a GitHub token or the OIDC request variables.
		unset GH_TOKEN GITHUB_TOKEN ACTIONS_ID_TOKEN_REQUEST_TOKEN ACTIONS_ID_TOKEN_REQUEST_URL
		export AI_ENGINE_READ_ONLY=true
		# No provider web search on either engine: the prompt carries private
		# bridge rows, and a search query could carry them out (claude_engine.py
		# `config --key web_search` honours this opt-out; codex gets the flag).
		export AI_ENGINE_WEB_SEARCH_DISABLED=true
		timeout -k 30 "${round_timeout}" \
			bash -c 'source "$0" || exit 2; claude_run_selected "$@"' "${engine_root}/scripts/ai_engine.sh" \
			TG_GROUP_POOL "${prompt}" "${out}" "${TARGET_DIR}" --codex-stdio -- \
			bash -c ': > "$0" && exec "$@"' "${codex_marker}" \
			bash "${engine_root}/scripts/codex_isolated_exec.sh" run --mode read-only \
				--workdir "${TARGET_DIR}" --web-search disabled -- \
				--ask-for-approval never \
				exec \
				--skip-git-repo-check \
				--model "${model}" \
				--sandbox read-only
	) 2> "${err}"
	local run_rc=$?
	# Engine stderr can echo the prompt (bridge rows: user IDs, message text)
	# and carries Codex tool output the model controls, so no line of it is
	# forwarded: a status line's shape does not prove its origin. It is written
	# to the 0700 runtime dir, which the EXIT trap deletes. The job log gets one
	# line built from runner-computed values only: the exit code, the stderr
	# line count and the engine named by the first AI_ENGINE_SELECTED line,
	# which ai_engine.sh writes before any engine (and so any model) runs.
	local engine_used="unknown" first_selected="" stderr_lines=0
	local selected_re='^AI_ENGINE_SELECTED role=TG_GROUP_POOL engine=(claude|codex) '
	first_selected="$(grep -a -m1 '^AI_ENGINE_SELECTED ' "${err}" 2>/dev/null | head -c 300)"
	[[ "${first_selected}" =~ ${selected_re} ]] && engine_used="${BASH_REMATCH[1]}"
	# claude_run_selected runs the codex command after claude_run falls back
	# (75; no new AI_ENGINE_SELECTED line). The marker written by the codex
	# command's runner-side wrapper decides it, not a stderr line, which the
	# model could forge.
	[ -f "${codex_marker}" ] && engine_used="codex"
	rm -f -- "${codex_marker}"
	stderr_lines="$(wc -l < "${err}" 2>/dev/null | tr -d '[:space:]')"
	[[ "${stderr_lines}" =~ ^[0-9]{1,9}$ ]] || stderr_lines=0
	echo "TG_GROUP_POOL_ENGINE round=${round} rc=${run_rc} engine=${engine_used} stderr_lines=${stderr_lines}" >&2
	tg_round_engine="${engine_used}"
	return "${run_rc}"
}

while :; do
	prompt_file="${runtime}/prompt-${round}.md"
	reply_file="${runtime}/reply-${round}.txt"
	if ! tg_py compose \
		--cadence="${cadence}" --run-id="${run_id}" \
		--round "${round}" --max-rounds "${TG_MAX_ROUNDS}" \
		--results-dir "${runtime}/results" --row-limit "${row_limit}" \
		--out "${prompt_file}"; then
		tg_empty prompt_failed
	fi
	round_budget=$((run_deadline - SECONDS))
	if [ "${round_budget}" -lt 60 ]; then
		tg_empty engine_timeout
	fi
	round_timeout="${engine_timeout}"
	[ "${round_budget}" -ge "${round_timeout}" ] || round_timeout="${round_budget}"
	engine_rc=0
	tg_run_engine "${prompt_file}" "${reply_file}" "${runtime}/engine-${round}.err" || engine_rc=$?
	case "${engine_rc}" in
		0) ;;
		76) tg_empty engine_refused ;;
		80) tg_empty engine_capacity_wait ;;
		124|137) tg_empty engine_timeout ;;
		*) tg_empty engine_failed ;;
	esac
	requests_dir="${runtime}/results/round-${round}"
	kind="$(tg_py classify --reply "${reply_file}" --requests-dir "${requests_dir}")" || kind="invalid reason=classify_failed"
	case "${kind}" in
		requests\ *)
			if [ "${round}" -ge "${TG_MAX_ROUNDS}" ]; then
				tg_empty rounds_exhausted
			fi
			for request in "${requests_dir}"/req-*.json; do
				[ -f "${request}" ] || continue
				[ "${SECONDS}" -lt "${run_deadline}" ] || break
				stem="${request%.json}"
				prepare_rc=0
				prepare_out="$(tg_py prepare-request --in "${request}" --out "${runtime}/prepared.json" --row-limit "${row_limit}")" || prepare_rc=$?
				if [ "${prepare_rc}" -ne 0 ]; then
					# Refused on the runner: not sent; the agent sees why next round.
					[[ "${prepare_out}" =~ ^[a-z_]{1,40}$ ]] || prepare_out="refused"
					printf '{"error":"%s"}' "${prepare_out}" > "${stem}.body"
					printf '2\n' > "${stem}.rc"
					rm -f -- "${runtime}/prepared.json"
					continue
				fi
				mv -f -- "${runtime}/prepared.json" "${request}"
				# Budget taken after prepare-request: `timeout 0` would disable the
				# cap and a negative value would fail with 125.
				bridge_budget=$((run_deadline - SECONDS))
				[ "${bridge_budget}" -ge 1 ] || break
				query_rc=0
				# Bounded by the remaining run budget. TMPDIR keeps the helper's
				# scratch (the OIDC request header) in the 0700 runtime dir, which
				# the EXIT trap removes even when `timeout` kills the helper.
				TMPDIR="${runtime}" timeout -k 5 "${bridge_budget}" \
					bash "${TG_SCRIPT_DIR}/cs_bridge_query.sh" < "${request}" > "${stem}.raw" || query_rc=$?
				head -c "${TG_BRIDGE_RESULT_MAX_BYTES}" "${stem}.raw" > "${stem}.body"
				rm -f -- "${stem}.raw"
				# Evidence is a successful read that returned data, not transport
				# success alone (an empty result or an error object does not count).
				if [ "${query_rc}" -eq 0 ] && tg_py evidence --body "${stem}.body" >/dev/null 2>&1; then
					bridge_ok=1
				fi
				printf '%s\n' "${query_rc}" > "${stem}.rc"
			done
			tg_log bridge "${kind// /_}"
			round=$((round + 1))
			;;
		proposals)
			# Daily and weekly kinds score or pick users: without one successful
			# bridge read they could only be invented, so fail closed.
			if [ "${cadence}" != "hourly" ] && [ "${bridge_ok}" -ne 1 ]; then
				tg_empty no_bridge_evidence
			fi
			validate_rc=0
			# Hourly runs without a successful bridge read keep only the kind
			# that needs no read data (activity_nudge); excluded
			# users found in successful bridge results are dropped.
			# Daily and weekly runs also fail closed (exit 3, no_exclusion_list)
			# unless a successful bridge result carried tg_group_settings'
			# excluded_user_ids list (an empty list counts).
			evidence_flag=()
			[ "${bridge_ok}" -eq 1 ] || evidence_flag=(--no-bridge-evidence)
			[ "${cadence}" = "hourly" ] || evidence_flag+=(--require-exclusion-list)
			proposals="$(tg_py validate --cadence="${cadence}" --run-id="${run_id}" --reply "${reply_file}" \
				--results-dir "${runtime}/results" "${evidence_flag[@]}" 2> "${runtime}/validate.err")" || validate_rc=$?
			counts="$(head -c 200 "${runtime}/validate.err" 2>/dev/null)"
			kept=0
			dropped=0
			[[ "${counts}" =~ kept=([0-9]{1,3}) ]] && kept="${BASH_REMATCH[1]}"
			[[ "${counts}" =~ dropped=([0-9]{1,6}) ]] && dropped="${BASH_REMATCH[1]}"
			# Issue #12915: per-kind drop counts. Only lines that fully match the
			# fixed-token shape are logged, so no other text reaches the job log.
			drop_re='^TG_GROUP_POOL_DROP kind=([a-z_]{1,40}) reason=(shape_mismatch|excluded_entry) count=([0-9]{1,6}) seen=([0-9]{1,6})$'
			while IFS= read -r drop_line; do
				[[ "${drop_line}" =~ ${drop_re} ]] || continue
				echo "${drop_line}"
				if [ "${BASH_REMATCH[2]}" = "shape_mismatch" ] && [ "${BASH_REMATCH[3]}" = "${BASH_REMATCH[4]}" ] && [ "$((10#${BASH_REMATCH[3]}))" -gt 0 ]; then
					tg_shape_alerts+=("every ${BASH_REMATCH[1]} item (n=$((10#${BASH_REMATCH[3]}))) was dropped because its data did not match the receiver shape.")
				fi
			done < <(head -c 4096 "${runtime}/validate.err" 2>/dev/null)
			if [ "${validate_rc}" -eq 3 ]; then
				tg_empty no_exclusion_list
			fi
			if [ "${validate_rc}" -ne 0 ]; then
				tg_empty validate_failed
			fi
			if [ "${kept}" = "0" ]; then
				tg_emit "${proposals}" empty valid "${kept}" "${dropped}"
			fi
			tg_emit "${proposals}" proposals valid "${kept}" "${dropped}"
			;;
		*)
			reason="${kind#invalid reason=}"
			[[ "${reason}" =~ ^[a-z_]{1,40}$ ]] || reason="unparsable"
			if [ "${reason}" = "not_json" ]; then
				# Issue #12084: log the reply's shape, never its content (it
				# holds private bridge rows).
				shape="$(tg_py reply-shape --reply "${reply_file}" 2>/dev/null | head -c 300)" || shape=""
				shape_re='^bytes=[0-9]+ fences=[0-9]+ first_char=(brace|fence|letter|other|empty) has_brace=[01] leading_text=[01] trailing_text=[01]$'
				[[ "${shape}" =~ ${shape_re} ]] || shape="unavailable"
				echo "TG_GROUP_POOL_REPLY_SHAPE round=${round} engine=${tg_round_engine} ${shape}"
			fi
			tg_empty "${reason}"
			;;
	esac
done
