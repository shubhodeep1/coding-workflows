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
# `proposals=[]` with a reason in the log.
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
	if [ -n "${GITHUB_OUTPUT:-}" ]; then
		printf 'proposals=%s\n' "${proposals}" >> "${GITHUB_OUTPUT}"
	fi
	if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
		printf '### Telegram group pool (%s)\n\n- outcome: `%s`\n- reason: `%s`\n- kept: %s\n- dropped: %s\n' \
			"${cadence}" "${outcome}" "${reason}" "${kept}" "${dropped}" >> "${GITHUB_STEP_SUMMARY}"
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
# Set to 1 once any bridge request in this run returned exit code 0.
bridge_ok=0

tg_run_engine()
{
	local prompt="$1" out="$2" err="$3"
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
			bash "${engine_root}/scripts/codex_isolated_exec.sh" run --mode read-only \
				--workdir "${TARGET_DIR}" --web-search disabled -- \
				--ask-for-approval never \
				exec \
				--skip-git-repo-check \
				--model "${model}" \
				--sandbox read-only
	) 2> "${err}"
	local run_rc=$?
	# Engine stderr can echo the prompt (bridge rows: user IDs, message text),
	# so it stays in the 0700 runtime dir; only the structured status lines of
	# ai_engine.sh / codex_isolated_exec.sh reach the job log. The same stream
	# carries Codex tool output the model controls, so a prefix alone is not
	# trusted: a line passes only as prefix, at most one lowercase word, then
	# key=value tokens with no spaces in values (no free text), at most 300
	# characters and 40 lines. Prose warnings stay in the runtime dir.
	grep -aE '^(::(warning|error|notice)::)?(CODEX_ISOLATION|CLAUDE_POOL|AI_ENGINE_[A-Z_]+)( [a-z_]+)?( [a-z_]+=[A-Za-z0-9_.:/@+,-]*)*$' "${err}" 2>/dev/null \
		| awk 'length($0) <= 300' | head -n 40 >&2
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
				[ "${query_rc}" -ne 0 ] || bridge_ok=1
				head -c "${TG_BRIDGE_RESULT_MAX_BYTES}" "${stem}.raw" > "${stem}.body"
				rm -f -- "${stem}.raw"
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
			# Hourly runs without a successful bridge read keep only the kinds
			# that need no read data (promo_copy, activity_nudge); excluded
			# users found in successful bridge results are dropped.
			evidence_flag=()
			[ "${bridge_ok}" -eq 1 ] || evidence_flag=(--no-bridge-evidence)
			proposals="$(tg_py validate --cadence="${cadence}" --run-id="${run_id}" --reply "${reply_file}" \
				--results-dir "${runtime}/results" "${evidence_flag[@]}" 2> "${runtime}/validate.err")" || validate_rc=$?
			counts="$(head -c 200 "${runtime}/validate.err" 2>/dev/null)"
			kept=0
			dropped=0
			[[ "${counts}" =~ kept=([0-9]{1,3}) ]] && kept="${BASH_REMATCH[1]}"
			[[ "${counts}" =~ dropped=([0-9]{1,6}) ]] && dropped="${BASH_REMATCH[1]}"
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
			tg_empty "${reason}"
			;;
	esac
done
