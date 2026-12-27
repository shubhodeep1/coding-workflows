#!/usr/bin/env bash
# ai_engine.sh — choose and run the model engine (codex or Claude) of one role.
#
# Source this file; it only defines functions. Every decision is made by
# scripts/claude_engine.py next to it, which reads the trusted
# .github/ai/claude_engine.json from the support checkout (never the caller's
# checkout) and falls back to "every role on codex" when it is missing.
#
#   ai_engine_for_role <role>
#       Prints `codex` or `claude` and logs
#       `AI_ENGINE_SELECTED role= engine= model= effort= source=` to stderr.
#       Order: CLAUDE_FIXER_ENABLED=false for the four review write roles
#       (codex, Phase 5c), work-item labels in AI_ENGINE_LABELS (`ai:codex` beats
#       `ai:engine-claude`), AI_ENGINE_<ROLE>, AI_ENGINE, the code default.
#   ai_engine_model <role> [model_hint]
#   ai_engine_effort <role> [effort_hint]
#       The Claude model and effort of a role (plan D3). The hint is the
#       role's existing model / reasoning variable; a model hint is used only
#       when it starts with `claude-`.
#   ai_engine_cli_version
#       The pinned @anthropic-ai/claude-code version.
#   ai_engine_fallback <role> <reason> [class]
#       Logs `AI_ENGINE_FALLBACK role= reason=`, appends one record to
#       AI_ENGINE_FALLBACK_RECORDS_FILE and sets AI_ENGINE_FALLBACK_EXIT
#       (plan D1, item 3e). Capacity reasons (`all_gated`, `all_usage_limit`)
#       or AI_ENGINE_FALLBACK_POLICY=always give 75: the caller runs codex and
#       at most one Telegram note is sent per job. With
#       CLAUDE_POOL_CAPACITY_WAIT_ENABLED on (the default since the Phase 4
#       resume pass landed, issue #7370; `false` turns it off) a
#       capacity reason under the policy `capacity` instead gives 80 (wait):
#       the record's action is `wait`, `AI_ENGINE_CAPACITY_WAIT role= reason=`
#       is logged, no Telegram note is sent and the caller must not run codex.
#       Every other reason under the default policy `capacity` gives 76 and
#       logs `::error::AI_ENGINE_FALLBACK_REFUSED role= reason=`: the caller
#       must fail (never run codex). The optional class can only demote a
#       reason to `non_capacity`. Always returns 0; callers use
#       AI_ENGINE_FALLBACK_EXIT. AI_ENGINE_LAST_FALLBACK_REASON holds the
#       sanitized reason afterwards, so a caller whose stderr is redirected
#       can log it.
#       Claude key broker outage (issue #12038): a `no_credential` fallback
#       whose pool reason is broker_unavailable_000/429/5xx
#       (ai_engine_broker_outage_pool_reason) gets class `broker_outage`.
#       Under the policy `capacity`, with the capacity wait on and
#       CLAUDE_CAPACITY_WAIT_STAGE `plan` or `implement`, it gives 80 (wait)
#       and also logs `AI_ENGINE_BROKER_OUTAGE_WAIT role= stage= pool_reason=`;
#       everywhere else it is refused (76) exactly as before, and its record
#       keeps class `non_capacity`. The policy `always` still gives 75.
#   ai_engine_capacity_wait_enabled
#       Returns 0 when CLAUDE_POOL_CAPACITY_WAIT_ENABLED is unset, empty or
#       `true` (any letter case). `false` is off; any other value is off with
#       a warning.
#   ai_engine_fallback_policy
#       `capacity` (default) or `always`; an unknown value is `capacity`.
#   ai_engine_fallback_class <reason>
#       `capacity` for all_gated / all_usage_limit, else `non_capacity`.
#   ai_engine_broker_outage_pool_reason
#       Prints the pool step's reason (CLAUDE_POOL_REASON, then
#       CLAUDE_POOL_REASON_FILE: regular file, first 64 bytes) only when it
#       is a transient broker outage, broker_unavailable_000, _429 or _5xx;
#       prints nothing otherwise (broker_refused_*, broker_not_configured,
#       oidc_unavailable and other codes stay final). Issue #12038.
#   ai_engine_no_account_reason [tier]
#       `all_gated` when the pool step gated every account
#       (CLAUDE_POOL_REASON or CLAUDE_POOL_REASON_FILE), else `no_credential`.
#       For tier `standard` or `utility` the tier's reason file
#       (CLAUDE_POOL_REASON_FILE.<tier>) is read first when it exists.
#   ai_engine_tier_fallback <role> <tier> <reason>
#       ai_engine_fallback for a role whose tier list is empty, with the
#       tier's reason (ai_engine_no_account_reason <tier>). While the core
#       list still has accounts, only that tier is out of capacity, so the
#       capacity wait is off for this call: the
#       role takes the codex fallback (exit 75) and no wait record opens the
#       pool-wide capacity tracker that would pause the core roles too.
#   ai_engine_role_tier <role>
#       The role's capacity tier (`core`, `standard` or `utility`) from
#       claude_engine.py; anything unresolvable is `core`.
#   ai_engine_pool_dir
#       The account pool directory (CLAUDE_ENGINE_POOL_DIR below).
#   ai_engine_claude_home
#       The isolated CLI's session store ($RUNNER_TEMP/claude-isolated-home),
#       where a resumable session's <id>.jsonl lives.
#   ai_engine_accounts [tier]
#       The usable account names, best first: each line of `order` that is a
#       valid name and has a regular, non-empty `tokens/<NAME>` file. For
#       tier `standard` or `utility` it reads `order.<tier>` (the accounts
#       under that tier's gate) and falls back to `order` when that file is
#       missing (an older pool action). No tier, or `core`, reads `order`.
#   claude_run <role> <prompt_file> <out_file> <workdir> [session_id]
#       Runs `claude -p` for the role on <workdir> and writes the final
#       result text to <out_file>, the file the codex path writes. It uses
#       the accounts of the role's capacity tier and logs
#       `AI_ENGINE_TIER role= tier= gate= accounts=` once per role per shell;
#       an empty tier list falls back with the tier's reason. The CLI
#       runs in the credential-free, network-isolated container of
#       codex_isolated_exec.sh (`run --engine claude`): a `read` profile sees
#       a read-only copy of <workdir>, a write profile edits a copy whose
#       changed regular files are copied back. Its session store is
#       ${RUNNER_TEMP}/claude-isolated-home, kept across calls in a job.
#       Returns 0 on success; 75 when Claude is out of capacity (every
#       account gated or at its usage limit, or any unavailability under
#       AI_ENGINE_FALLBACK_POLICY=always), after logging AI_ENGINE_FALLBACK,
#       so the caller runs the codex path (D1); 80 instead of 75 when the
#       capacity wait is on (ai_engine_capacity_wait_enabled): the caller
#       must not run codex; 76 when Claude is unavailable
#       for any other reason (no isolation support, Docker or image, no
#       credential, no policy, a rejected token or dead relay) under the
#       default policy `capacity`: the caller fails closed and never runs
#       codex; 124 on a timeout; any other non-zero status on a crash, which
#       follows the role's existing retry rules. A crash before any model
#       call (classify's account_crash: is_error, num_turns<=1, no tokens,
#       empty modelUsage) is an account failure: it logs `CLAUDE_POOL
#       crash_detail role= account= exit_code= action=next_account result=`
#       (the first 400 printable characters of the result text, `empty` or
#       `no_result_event`) and tries the next account; any other crash logs
#       the same line with action=stop and returns non-zero. When every
#       account crashed that way it falls back with reason
#       all_accounts_crashed (non_capacity, like all_accounts_failed; issue
#       #11138). Returns 1 without starting
#       the CLI when the account pool directory overlaps <workdir>, the session
#       store (ai_engine_claude_home) or an AI_ENGINE_INCLUDE_PATHS entry (logged `CLAUDE_POOL ... reason=pool_overlap`).
#       AI_ENGINE_LAST_RUN_DIR names the run directory afterwards; it holds
#       transcript-<NAME>.jsonl and stderr-<NAME>.txt for each account tried.
#       An IMPLEMENT or IMPLEMENT_REPAIR run with the write profile stages
#       each .claude/skills/** path the trusted automation-path grant
#       (AUTOMATION_PATH_GRANT_FILE, issue ISSUE_NUMBER) names exactly into
#       <workdir>/.ai/claude-skill-staging/, prepends a notice to the prompt
#       and afterwards copies back only those paths, refuses every other
#       staged file and removes the directory on every outcome (INT/TERM
#       included); staging needs ALLOW_WORKFLOW_EDITS=true; it logs
#       `CLAUDE_SKILL_STAGING outcome=<copied|refused|none> paths=<n> role=`
#       (issue #11012). The .claude/** deny rules stay in the settings.
#   claude_run_selected <role> <prompt_file> <out_file> <workdir> [--codex-stdio] -- <codex command...>
#       Resolves the role's engine (ai_engine_for_role). On codex it runs the
#       caller's codex command unchanged (as given, or with
#       `< prompt_file > out_file` under --codex-stdio) and returns its
#       status. On claude it runs claude_run read-only (AI_ENGINE_READ_ONLY)
#       with SUPPORT_ROOT_DIR / SUPPORT_INSTRUCTIONS_FILE pointing at the
#       directory this file was sourced from, wrapped in codex_heartbeat.sh
#       when present; exit 75 (Claude out of capacity) runs the codex command,
#       any other status (including 76, a refused fallback, and 80, a capacity
#       wait) is returned as is. Sets AI_ENGINE_LAST_SELECTED to
#       `codex`, `claude` or `claude->codex`.
#   ai_engine_stage_support <source_root> <dest_root>
#       Copies the fixed list of engine support files (this file, the
#       policy, relay, isolation helper and its support files, the stall
#       guard, heartbeat, guard hook, engine config and instructions) from a
#       verified checkout into <dest_root>, keeping the repository layout.
#       A missing required file, a symlink or a non-regular file fails the
#       whole copy and removes <dest_root>. Callers source ai_engine.sh only
#       from such a root (default ${RUNNER_TEMP}/claude-engine-support,
#       CLAUDE_ENGINE_SUPPORT_DIR), never from the checkout being worked on.
#
# Inputs (environment):
#   AI_ENGINE_LABELS        work-item labels (comma/space list or JSON list)
#   AI_ENGINE, AI_ENGINE_<ROLE>   `codex` | `claude`
#   CLAUDE_FIXER_ENABLED    `false` keeps REVIEW_EDITOR, REVIEW_CONSOLIDATOR,
#                           CONFLICT_RESOLVER and RB_JUDGE on codex (Q35)
#   AI_ENGINE_MODEL_HINT, AI_ENGINE_EFFORT_HINT   claude_run's D3 hints
#   CLAUDE_ENGINE_POOL_DIR  account pool written by the token step
#                           (default ${RUNNER_TEMP}/claude-pool): `order`
#                           lists account names, best first; `tokens/<NAME>`
#                           holds each token (0600)
#   ALLOW_WORKFLOW_EDITS    `true` lifts the .github/workflows deny rules (P5)
#   AI_ENGINE_READ_ONLY     `true` runs a write role with the read profile
#   AI_ENGINE_FALLBACK_POLICY  `capacity` (default) | `always` (D1 rollback)
#   CLAUDE_POOL_CAPACITY_WAIT_ENABLED  on (default) turns a capacity fallback
#                           into a wait (exit 80); `false` restores codex
#                           (issues #7251, #7370)
#   AI_ENGINE_FALLBACK_RECORDS_FILE  fallback records the job's report step
#                           reads (default
#                           ${RUNNER_TEMP}/ai-engine-fallback-records.tsv)
#   CLAUDE_POOL_REASON, CLAUDE_POOL_REASON_FILE  the pool step's outcome
#                           (file default ${RUNNER_TEMP}/claude-pool-reason;
#                           tier outcomes in <file>.standard / <file>.utility)
#   AI_ENGINE_INCLUDE_PATHS newline-separated trusted runtime paths the prompt
#                           names, passed to the container as --include
#                           (default empty; the security audit's oversized-
#                           file export)
#   SUPPORT_INSTRUCTIONS_FILE   unattended_system_instructions.md
#   CLAUDE_SKILL_STAGING_ENABLED  `true` (default) stages granted
#                           .claude/skills paths for implement write runs;
#                           `false`, `0`, `no` or `off` keeps the old behaviour
#   AI_ENGINE_PROMPT_TOO_LONG_FILE  when non-empty (default empty: no write)
#                           and not a symlink, claude_run writes one line
#                           `tokens=<n|unknown> limit=<n|unknown>` there on a
#                           `prompt_too_long` outcome (issue #11177) and
#                           returns 1 without trying another account
#   AUTOMATION_PATH_GRANT_FILE, ISSUE_NUMBER  the trusted exact-path grant
#                           snapshot (default
#                           ${RUNTIME_DIR}/automation_path_grant.json) and the
#                           issue it must name; read only by skill staging
#
# The OAuth token never reaches the CLI: scripts/claude_anthropic_relay.py
# reads it from the pool file on the host and swaps it into each request; the
# container holds a placeholder. It never appears in argv, a log line, the
# environment or a file outside the pool directory.

if [ "${_AI_ENGINE_LOADED:-}" = "true" ]; then
	return 0 2>/dev/null || true
fi
_AI_ENGINE_LOADED="true"

_AI_ENGINE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_AI_ENGINE_EXIT_FALLBACK=75
# Public exit code of a refused (non-capacity) fallback (plan item 3e, D1).
_AI_ENGINE_EXIT_REFUSED=76
# Public exit code of a capacity wait (issue #7251): Claude is out of
# capacity and CLAUDE_POOL_CAPACITY_WAIT_ENABLED=true; codex must not run.
_AI_ENGINE_EXIT_WAIT=80
# Set by ai_engine_fallback: 75 (run codex), 76 (refused, fail closed) or 80
# (capacity wait, fail without codex).
AI_ENGINE_FALLBACK_EXIT="${_AI_ENGINE_EXIT_FALLBACK}"
readonly -a _AI_ENGINE_SANDBOX_ONLY_ROLES=(REVIEW_EDITOR REVIEW_CONSOLIDATOR RB_JUDGE CONFLICT_RESOLVER)
# Roles whose AI_ENGINE_TIER line claude_run already logged in this shell
# (space-delimited); a call from a subshell may log again, which is harmless.
_AI_ENGINE_TIER_LOGGED_ROLES=""

_ai_engine_py()
{
	PYTHONDONTWRITEBYTECODE=1 python3 -I -B "${_AI_ENGINE_DIR}/claude_engine.py" "$@"
}

_ai_engine_valid_role()
{
	[[ "${1:-}" =~ ^[A-Z][A-Z_]{0,39}$ ]]
}

ai_engine_for_role()
{
	local role="${1:-}" resolved engine
	if ! _ai_engine_valid_role "${role}"; then
		echo "::warning::AI engine: invalid role '${role}'; using codex." >&2
		printf 'codex\n'
		return 0
	fi
	if ! resolved="$(_ai_engine_py resolve --role "${role}" --model-hint "${AI_ENGINE_MODEL_HINT:-}" --effort-hint "${AI_ENGINE_EFFORT_HINT:-}")"; then
		echo "::warning::AI engine: could not resolve role ${role}; using codex." >&2
		echo "AI_ENGINE_SELECTED role=${role} engine=codex model= effort= source=error" >&2
		printf 'codex\n'
		return 0
	fi
	engine="$(printf '%s' "${resolved}" | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["engine"])')" || engine="codex"
	printf '%s' "${resolved}" | python3 -I -c '
import json, sys
r = json.load(sys.stdin)
print("AI_ENGINE_SELECTED role={role} engine={engine} model={model} effort={effort} source={source}".format(**r))
' >&2 || true
	printf '%s\n' "${engine}"
}

ai_engine_model()
{
	local role="${1:-}" hint="${2:-}"
	_ai_engine_valid_role "${role}" || return 2
	_ai_engine_py resolve --role "${role}" --model-hint "${hint}" --field model
}

ai_engine_effort()
{
	local role="${1:-}" hint="${2:-}"
	_ai_engine_valid_role "${role}" || return 2
	_ai_engine_py resolve --role "${role}" --effort-hint "${hint}" --field effort
}

ai_engine_cli_version()
{
	_ai_engine_py config --key cli_version
}

ai_engine_fallback_policy()
{
	case "${AI_ENGINE_FALLBACK_POLICY:-capacity}" in
		capacity) printf 'capacity\n' ;;
		always) printf 'always\n' ;;
		*)
			# Fail closed: an unknown value never widens the codex fallback.
			echo "::warning::AI engine: unknown AI_ENGINE_FALLBACK_POLICY; using capacity." >&2
			printf 'capacity\n'
			;;
	esac
}

ai_engine_fallback_class()
{
	case "${1:-}" in
		all_gated|all_usage_limit) printf 'capacity\n' ;;
		*) printf 'non_capacity\n' ;;
	esac
}

ai_engine_broker_outage_pool_reason()
{
	local token="${CLAUDE_POOL_REASON:-}" reason_file="${CLAUDE_POOL_REASON_FILE:-${RUNNER_TEMP:-/tmp}/claude-pool-reason}"
	if [ -z "${token}" ] && [ -f "${reason_file}" ] && [ ! -L "${reason_file}" ]; then
		token="$(head -c 64 -- "${reason_file}" 2>/dev/null | tr -d '[:space:]')" || token=""
	fi
	if [[ "${token}" =~ ^broker_unavailable_(000|429|5[0-9][0-9])$ ]]; then
		printf '%s\n' "${token}"
	fi
	return 0
}

ai_engine_capacity_wait_enabled()
{
	# On by default since Phase 4 of the capacity-wait plan (issue #7370): the
	# hourly capacity-resume pass in orchestrate_poll.yml re-dispatches
	# waiting work. Workflows pass the repo variable explicitly (off for the
	# `core` install profile, which has no poll wrapper); `false` rolls back.
	local raw="${CLAUDE_POOL_CAPACITY_WAIT_ENABLED:-}"
	# Trim surrounding whitespace like provider_outage.py's .strip(), so both
	# read the same value as on or off.
	raw="${raw#"${raw%%[![:space:]]*}"}"
	raw="${raw%"${raw##*[![:space:]]}"}"
	case "${raw,,}" in
		""|true) return 0 ;;
		false) return 1 ;;
		*)
			echo "::warning::AI engine: invalid CLAUDE_POOL_CAPACITY_WAIT_ENABLED; capacity wait off." >&2
			return 1
			;;
	esac
}

ai_engine_no_account_reason()
{
	local tier="${1:-core}" reason_file="${CLAUDE_POOL_REASON_FILE:-${RUNNER_TEMP:-/tmp}/claude-pool-reason}" token=""
	if [ "${CLAUDE_POOL_REASON:-}" = "all_gated" ]; then
		printf 'all_gated\n'
		return 0
	fi
	# A capacity tier's own outcome first (an empty tier list is `all_gated`);
	# an older pool action wrote only the core file.
	case "${tier}" in
		standard|utility)
			if [ -f "${reason_file}.${tier}" ] && [ ! -L "${reason_file}.${tier}" ]; then
				reason_file="${reason_file}.${tier}"
			fi
			;;
	esac
	if [ -f "${reason_file}" ] && [ ! -L "${reason_file}" ]; then
		token="$(head -c 64 -- "${reason_file}" 2>/dev/null | tr -d '[:space:]')" || token=""
	fi
	if [ "${token}" = "all_gated" ]; then
		printf 'all_gated\n'
	else
		printf 'no_credential\n'
	fi
}

ai_engine_tier_fallback()
{
	local role="${1:-unknown}" tier="${2:-core}" reason="${3:-no_credential}" core_count=0
	case "${tier}" in
		standard|utility)
			core_count="$(ai_engine_accounts core 2>/dev/null | wc -l | tr -d '[:space:]')" || core_count=0
			;;
	esac
	if [ "${core_count:-0}" -gt 0 ] 2>/dev/null; then
		CLAUDE_POOL_CAPACITY_WAIT_ENABLED=false ai_engine_fallback "${role}" "${reason}"
	else
		ai_engine_fallback "${role}" "${reason}"
	fi
}

ai_engine_fallback()
{
	local role="${1:-unknown}" reason="${2:-unknown}" demote="${3:-}" class policy action record_role records_file
	local broker_pool_reason="" broker_wait_stage=""
	reason="$(printf '%s' "${reason}" | tr -c 'A-Za-z0-9_.-' '_' | cut -c1-60)"
	# shellcheck disable=SC2034  # read by callers whose stderr is redirected
	AI_ENGINE_LAST_FALLBACK_REASON="${reason}"
	echo "AI_ENGINE_FALLBACK role=${role} reason=${reason}" >&2
	class="$(ai_engine_fallback_class "${reason}")"
	# The caller's class can only demote a capacity reason (D3), never promote.
	[ "${demote}" = "non_capacity" ] && class="non_capacity"
	policy="$(ai_engine_fallback_policy)"
	# Claude key broker outage (issue #12038): the broker answered 000, 429 or
	# 5xx, so waiting fixes it. Only the plan and implement stages wait (their
	# callers handle exit 80); every other caller keeps the refusal, and the
	# record keeps class non_capacity for it, so heal payloads do not change.
	if [ "${reason}" = "no_credential" ] && [ "${class}" = "non_capacity" ] && [ "${demote}" != "non_capacity" ]; then
		broker_pool_reason="$(ai_engine_broker_outage_pool_reason)"
	fi
	if [ -n "${broker_pool_reason}" ] && [ "${policy}" != "always" ] && ai_engine_capacity_wait_enabled; then
		case "${CLAUDE_CAPACITY_WAIT_STAGE:-}" in
			plan|implement) broker_wait_stage="${CLAUDE_CAPACITY_WAIT_STAGE}" ;;
		esac
	fi
	if [ -n "${broker_wait_stage}" ]; then
		class="broker_outage"
		action="wait"
		AI_ENGINE_FALLBACK_EXIT="${_AI_ENGINE_EXIT_WAIT}"
	elif [ "${policy}" != "always" ] && [ "${class}" = "capacity" ] && ai_engine_capacity_wait_enabled; then
		action="wait"
		AI_ENGINE_FALLBACK_EXIT="${_AI_ENGINE_EXIT_WAIT}"
	elif [ "${policy}" = "always" ] || [ "${class}" = "capacity" ]; then
		action="codex"
		AI_ENGINE_FALLBACK_EXIT="${_AI_ENGINE_EXIT_FALLBACK}"
	else
		action="refused"
		AI_ENGINE_FALLBACK_EXIT="${_AI_ENGINE_EXIT_REFUSED}"
	fi
	# One record per fallback for the job's report step; fail open.
	record_role="$(printf '%s' "${role}" | tr -c 'A-Z0-9_' '_' | cut -c1-40)"
	[[ "${record_role}" =~ ^[A-Z] ]] || record_role="UNKNOWN"
	records_file="${AI_ENGINE_FALLBACK_RECORDS_FILE:-${RUNNER_TEMP:-/tmp}/ai-engine-fallback-records.tsv}"
	if [ ! -L "${records_file}" ]; then
		printf 'v1\t%s\t%s\t%s\t%s\t%s\t%s\n' "$(date -u +%s)" "${record_role}" "${reason}" "${class}" "${action}" "${policy}" \
			>> "${records_file}" 2>/dev/null || true
	fi
	if [ "${action}" = "refused" ]; then
		echo "::error::AI_ENGINE_FALLBACK_REFUSED role=${role} reason=${reason}" >&2
		return 0
	fi
	if [ "${action}" = "wait" ]; then
		# No codex runs, so no codex-fallback note: the job's report step
		# (ai_engine_fallback_report.sh) records the wait and alerts once.
		echo "AI_ENGINE_CAPACITY_WAIT role=${role} reason=${reason}" >&2
		if [ -n "${broker_wait_stage}" ]; then
			echo "AI_ENGINE_BROKER_OUTAGE_WAIT role=${role} stage=${broker_wait_stage} pool_reason=${broker_pool_reason}" >&2
		fi
		return 0
	fi
	# The Claude review-panel slot has no codex path: it retries its pool
	# fallback model or is skipped (skipped_pool), so say so in the alert.
	local fallback_action="running codex"
	[ "${role}" != "PANEL_REVIEWER" ] || fallback_action="the review-panel slot retries its pool fallback model or is skipped, no codex fallback"
	local marker="${RUNNER_TEMP:-/tmp}/ai-engine-fallback-notified"
	[ -e "${marker}" ] && return 0
	# Claude pool capacity (issue #6633): the "Record Claude pool capacity"
	# step already sent the one deduplicated capacity alert for this event.
	if [ "${CLAUDE_POOL_REASON:-}" = "all_gated" ] && [ "${PROVIDER_OUTAGE_CAPACITY_ALERTED:-false}" = "true" ]; then
		return 0
	fi
	: > "${marker}" 2>/dev/null || return 0
	(
		if ! type tg_send_msg >/dev/null 2>&1 && [ -f "${_AI_ENGINE_DIR}/tg_helpers.sh" ]; then
			# shellcheck disable=SC1091
			source "${_AI_ENGINE_DIR}/tg_helpers.sh"
		fi
		if type tg_send_msg >/dev/null 2>&1; then
			# DEBUG: the role already fell back on its own.
			tg_send_msg "AI engine: Claude unavailable for ${role} (${reason}) in ${GITHUB_REPOSITORY:-unknown} run ${GITHUB_RUN_ID:-local}; ${fallback_action}." "DEBUG" >/dev/null
		fi
	) 2>/dev/null || true
	return 0
}

ai_engine_claude_home()
{
	# The isolated CLI's ~/.claude (session store), kept across claude_run
	# calls in a job; callers that look for a resumable session use it.
	printf '%s\n' "${RUNNER_TEMP:-/tmp}/claude-isolated-home"
}

ai_engine_pool_dir()
{
	printf '%s\n' "${CLAUDE_ENGINE_POOL_DIR:-${RUNNER_TEMP:-/tmp}/claude-pool}"
}

ai_engine_role_tier()
{
	local role="${1:-}" tier=""
	if _ai_engine_valid_role "${role}"; then
		tier="$(_ai_engine_py resolve --role "${role}" --field tier 2>/dev/null)" || tier=""
	fi
	case "${tier}" in
		core|standard|utility) printf '%s\n' "${tier}" ;;
		*) printf 'core\n' ;;
	esac
}

ai_engine_accounts()
{
	local tier="${1:-core}" pool_dir name token_file order_file
	pool_dir="$(ai_engine_pool_dir)"
	order_file="${pool_dir}/order"
	case "${tier}" in
		core) ;;
		standard|utility)
			# A symlinked tier list is ignored; `order` is never wider than core.
			if [ -f "${pool_dir}/order.${tier}" ] && [ ! -L "${pool_dir}/order.${tier}" ]; then
				order_file="${pool_dir}/order.${tier}"
			elif [ -f "${order_file}" ]; then
				# Seen only with an older pool action: a current one writes
				# every tier list or fails the whole pool.
				echo "CLAUDE_POOL tier_list_missing tier=${tier} fallback=order" >&2
			fi
			;;
		*) echo "::warning::AI engine: unknown capacity tier; using the core account list." >&2 ;;
	esac
	[ -f "${order_file}" ] || return 0
	while IFS= read -r name || [ -n "${name}" ]; do
		[[ "${name}" =~ ^[A-Z0-9_]{1,64}$ ]] || continue
		token_file="${pool_dir}/tokens/${name}"
		if [ -f "${token_file}" ] && [ ! -L "${token_file}" ] && [ -s "${token_file}" ]; then
			printf '%s\n' "${name}"
		else
			echo "CLAUDE_POOL account_skipped account=${name} reason=token_missing" >&2
		fi
	done < "${order_file}"
}

_ai_engine_path_within()
{
	# 0 when <path> is <dir> or lies beneath it; both already resolved.
	local path="${1:-}" dir="${2%/}"
	[ -n "${path}" ] || return 1
	[ "${path}" = "${dir}" ] && return 0
	case "${path}/" in "${dir}/"*) return 0 ;; esac
	return 1
}

_ai_engine_pool_isolated()
{
	# 0 when the account pool <pool_dir> neither contains nor lies inside
	# <workdir> (the model's snapshot), the session store bind-mounted as
	# ~/.claude (ai_engine_claude_home) or any AI_ENGINE_INCLUDE_PATHS entry
	# (a read-only mount). Symlinks are resolved; an unresolvable pool or
	# workdir counts as an overlap, so the caller fails closed (issue #6642).
	local pool workdir include_path include_real home_real
	pool="$(realpath -e -- "${1:-}" 2>/dev/null)" || return 1
	workdir="$(realpath -e -- "${2:-}" 2>/dev/null)" || return 1
	if _ai_engine_path_within "${pool}" "${workdir}" || _ai_engine_path_within "${workdir}" "${pool}"; then
		return 1
	fi
	# The session store may not exist yet (the helper creates it), so -m.
	home_real="$(realpath -m -- "$(ai_engine_claude_home)" 2>/dev/null)" || return 1
	if _ai_engine_path_within "${pool}" "${home_real}" || _ai_engine_path_within "${home_real}" "${pool}"; then
		return 1
	fi
	while IFS= read -r include_path; do
		[ -n "${include_path}" ] || continue
		include_real="$(realpath -m -- "${include_path}" 2>/dev/null)" || return 1
		if _ai_engine_path_within "${include_real}" "${pool}" || _ai_engine_path_within "${pool}" "${include_real}"; then
			return 1
		fi
	done <<< "${AI_ENGINE_INCLUDE_PATHS:-}"
	return 0
}

AI_ENGINE_CLAUDE_NO_WEB_NOTE='## Engine capabilities

This run uses the Claude engine. Web search and web fetch are not available here; do not try them, even where a task prompt or these instructions say web search is available (that text is written for Codex runs). Take facts from outside the repository, such as a release tag'"'"'s commit SHA, a package version or an API endpoint, only from the task text and the repository. Use a fact the task states as verified as given. When a fact the task depends on is not there, do not guess it: ask for it only where this phase allows questions, otherwise emit `BLOCKED: <short reason>` or the phase'"'"'s structured result.'

# The note used instead of AI_ENGINE_CLAUDE_NO_WEB_NOTE while claude_engine.json
# `web_search` is on (the default): the run has the provider WebSearch tool,
# which the host relay admits with --allow-web-search, but still no web fetch.
AI_ENGINE_CLAUDE_WEB_SEARCH_NOTE='## Engine capabilities

This run uses the Claude engine. The `WebSearch` tool is available: use it for public third-party documentation, library references, RFCs and similar public sources, never for private or auth-walled resources. This holds even where a task prompt says Claude-engine runs have no web search (that text predates the tool). Web fetch is not available, and this container has no network of its own, so do not try to download pages or packages. A fact the task states as verified is used as given. When a fact the task depends on is in neither the task text, the repository nor a search result from an official source, do not guess it: ask for it only where this phase allows questions, otherwise emit `BLOCKED: <short reason>` or the phase'"'"'s structured result.'

# The note used while agent web fetch is on for the run (Refs #10805, P2;
# web_egress_fetch_decide below): WebFetch goes through the host web-broker,
# which admits only allowlisted hosts and records every decision.
AI_ENGINE_CLAUDE_WEB_FETCH_NOTE='## Engine capabilities

This run uses the Claude engine. The `WebFetch` tool is available, but only for domains on the pipeline'"'"'s allowlist (official documentation sites such as language, library and vendor docs). A fetch of any other domain is refused; that refusal is expected and logged, so do not retry it or try to get around it, and do not try other ways to reach the network. The `WebSearch` tool can be used when it is in your tool list, for public third-party documentation, library references, RFCs and similar public sources, never for private or auth-walled resources. This container has no other network, so do not try to download packages. A fact the task states as verified is used as given. When a fact the task depends on is in neither the task text, the repository, a search result nor a fetched page from an official source, do not guess it: ask for it only where this phase allows questions, otherwise emit `BLOCKED: <short reason>` or the phase'"'"'s structured result.'

# Agent web fetch decision (Refs #10805, P2) for one Claude role. Prints
# `true` or `false`; every `false` logs
# `WEB_EGRESS outcome=skipped reason=<token> role=<role>` on stderr. Off when
# WEB_EGRESS_FETCH_ENABLED (default true) is not `true` (reason=disabled), for
# the security roles (claude_engine.py web-fetch-allowed; reason=security_role,
# or role_check_failed when the check errors) and when the staged
# web_egress_config.py is missing (reason=config_missing), as are the staged
# web_egress_launch.sh (reason=launcher_missing) or dependency_registry_proxy.py
# (reason=proxy_unsupported). The launchers' web_egress_launch.sh then checks
# that the proxy has web-broker, the lists and the broker.
web_egress_fetch_decide()
{
	local web_egress_role="${1:-}" web_egress_allowed
	[[ "${web_egress_role}" =~ ^[A-Z][A-Z0-9_]{0,63}$ ]] || web_egress_role="unknown"
	if [ "${WEB_EGRESS_FETCH_ENABLED:-true}" != "true" ]; then
		echo "WEB_EGRESS outcome=skipped reason=disabled role=${web_egress_role}" >&2
		echo false
		return 0
	fi
	if ! web_egress_allowed="$(_ai_engine_py web-fetch-allowed --role "${web_egress_role}" 2>/dev/null)"; then
		echo "WEB_EGRESS outcome=skipped reason=role_check_failed role=${web_egress_role}" >&2
		echo false
		return 0
	fi
	if [ "${web_egress_allowed}" != "true" ]; then
		echo "WEB_EGRESS outcome=skipped reason=security_role role=${web_egress_role}" >&2
		echo false
		return 0
	fi
	if [ ! -f "${_AI_ENGINE_DIR}/web_egress_config.py" ] || [ -L "${_AI_ENGINE_DIR}/web_egress_config.py" ]; then
		echo "WEB_EGRESS outcome=skipped reason=config_missing role=${web_egress_role}" >&2
		echo false
		return 0
	fi
	# The launcher and the proxy are staged beside this file too; without them
	# the start is certain to be skipped, so the run keeps today's note.
	if [ ! -f "${_AI_ENGINE_DIR}/web_egress_launch.sh" ] || [ -L "${_AI_ENGINE_DIR}/web_egress_launch.sh" ]; then
		echo "WEB_EGRESS outcome=skipped reason=launcher_missing role=${web_egress_role}" >&2
		echo false
		return 0
	fi
	if [ ! -f "${_AI_ENGINE_DIR}/dependency_registry_proxy.py" ] || [ -L "${_AI_ENGINE_DIR}/dependency_registry_proxy.py" ]; then
		echo "WEB_EGRESS outcome=skipped reason=proxy_unsupported role=${web_egress_role}" >&2
		echo false
		return 0
	fi
	echo true
	return 0
}

_ai_engine_json_field()
{
	python3 -I -c 'import json,sys; print(json.loads(sys.argv[1])[sys.argv[2]])' "$1" "$2"
}

# One `CLAUDE_POOL crash_detail` line for a crashed claude_run account (issue
# #11138, the Q65 format of review_untrusted_sandbox.sh plus action=):
# <role> <account> <exit_code> <next_account|stop> <result_file>. The result
# text is untrusted provider output: the first 400 bytes, newlines and tabs
# as spaces, printable characters only and `##[` defanged, so it can never
# start a workflow command. An empty <result_file> means no result event.
_ai_engine_crash_detail()
{
	local role="$1" account="$2" exit_code="$3" action="$4" result_file="${5:-}" text=""
	if [ -z "${result_file}" ]; then
		text="no_result_event"
	elif [ -f "${result_file}" ] && [ ! -L "${result_file}" ]; then
		text="$(head -c 400 -- "${result_file}" 2>/dev/null | tr '\n\r\t' '   ' | tr -cd '[:print:]')" || text=""
		text="${text//'##['/'##\['}"
	fi
	echo "CLAUDE_POOL crash_detail role=${role} account=${account} exit_code=${exit_code} action=${action} result=${text:-empty}" >&2
}

# The system instructions a Claude run gets: the trusted
# unattended_system_instructions.md plus a note on the run's web tools:
# AI_ENGINE_CLAUDE_WEB_SEARCH_NOTE while claude_engine.json `web_search` is on,
# else AI_ENGINE_CLAUDE_NO_WEB_NOTE (also when the config cannot be read, as in
# claude_run, so the note always matches the tool list and the relay flag).
# The relay refuses provider web_search/web_fetch (claude_anthropic_relay.py,
# #6494), while the shared prompts were written for Codex, which has
# `--web-search live`; a planner told it can search blocked on a tag SHA it
# could not look up (#7357). Prints the path of a copy under RUNNER_TEMP; a
# failed copy prints the original, so the run still starts.
# Optional first argument `true` (web_egress_fetch_decide's result) picks
# AI_ENGINE_CLAUDE_WEB_FETCH_NOTE; without it the choice above is unchanged.
_ai_engine_instructions_file()
{
	local candidate combined web_note="${AI_ENGINE_CLAUDE_NO_WEB_NOTE}"
	if [ "${1:-false}" = "true" ]; then
		web_note="${AI_ENGINE_CLAUDE_WEB_FETCH_NOTE}"
	elif [ "$(_ai_engine_py config --key web_search 2>/dev/null || echo false)" = "true" ]; then
		web_note="${AI_ENGINE_CLAUDE_WEB_SEARCH_NOTE}"
	fi
	for candidate in \
		"${SUPPORT_INSTRUCTIONS_FILE:-}" \
		"${SUPPORT_ROOT_DIR:+${SUPPORT_ROOT_DIR}/unattended_system_instructions.md}" \
		"${GITHUB_WORKSPACE:+${GITHUB_WORKSPACE}/.codex-workflow-src/unattended_system_instructions.md}" \
		"${_AI_ENGINE_DIR}/../unattended_system_instructions.md"; do
		if [ -n "${candidate}" ] && [ -f "${candidate}" ]; then
			if combined="$(mktemp "${RUNNER_TEMP:-/tmp}/claude-instructions-XXXXXXXX.md" 2>/dev/null)" \
				&& { cat -- "${candidate}" && printf '\n\n%s\n' "${web_note}"; } > "${combined}" 2>/dev/null; then
				printf '%s\n' "${combined}"
			else
				[ -z "${combined:-}" ] || rm -f -- "${combined}"
				printf '%s\n' "${candidate}"
			fi
			return 0
		fi
	done
	return 1
}

# Granted .claude/skills edits (issue #11012). The .claude/** deny rules of
# scripts/claude_settings.json.tmpl stay in place; an implement-phase write
# run instead gets a staged copy of every .claude/skills/** path the trusted
# automation-path grant names exactly, and _ai_engine_skill_staging_finish
# copies back only those paths. files_touched_scope_guard.py still checks the
# result (ALLOW_WORKFLOW_EDITS, a trusted author, an exact entry per path).
_AI_ENGINE_SKILL_STAGING_REL=".ai/claude-skill-staging"
_AI_ENGINE_SKILL_STAGING_MAX=50
readonly -a _AI_ENGINE_SKILL_STAGING_ROLES=(IMPLEMENT IMPLEMENT_REPAIR)
# Set by _ai_engine_skill_staging_prepare: the prompt file claude_run feeds,
# the live staging directory (empty when none) and the saved signal traps.
_AI_ENGINE_SKILL_STAGING_PROMPT_FILE=""
_AI_ENGINE_SKILL_STAGING_ACTIVE=""
_AI_ENGINE_SKILL_STAGING_ROLE=""
_AI_ENGINE_SKILL_STAGING_CREATED_AI="false"
_AI_ENGINE_SKILL_STAGING_PREV_INT=""
_AI_ENGINE_SKILL_STAGING_PREV_TERM=""
# Saved at prepare so the INT/TERM handler can run the normal copy-back.
_AI_ENGINE_SKILL_STAGING_WORKDIR=""
_AI_ENGINE_SKILL_STAGING_RUN_DIR=""
_AI_ENGINE_SKILL_STAGING_INTERRUPTED="false"

_ai_engine_skill_staging_enabled()
{
	local raw="${CLAUDE_SKILL_STAGING_ENABLED:-true}"
	raw="${raw#"${raw%%[![:space:]]*}"}"
	raw="${raw%"${raw##*[![:space:]]}"}"
	case "${raw,,}" in
		false|0|no|off) return 1 ;;
		""|true|1|yes|on) return 0 ;;
		*)
			echo "::warning::AI engine: invalid CLAUDE_SKILL_STAGING_ENABLED; skill staging stays on." >&2
			return 0
			;;
	esac
}

_ai_engine_skill_staging_path_ok()
{
	# The exact shape of a stageable path: under .claude/skills/<name>, no
	# glob character, no empty, `.` or `..` segment, no trailing slash.
	local rel="${1:-}" segment
	[[ "${rel}" =~ ^\.claude/skills/[A-Za-z0-9._/-]+$ ]] || return 1
	case "${rel}" in */) return 1 ;; esac
	local IFS='/'
	for segment in ${rel}; do
		case "${segment}" in ""|.|..) return 1 ;; esac
	done
	return 0
}

_ai_engine_skill_staging_safe_target()
{
	# 0 when no existing component of <workdir>/<rel> is a symlink, every
	# existing parent is a directory and an existing target is a regular file.
	local workdir="${1:-}" rel="${2:-}" node part
	local -a parts=()
	IFS='/' read -r -a parts <<< "${rel}"
	node="${workdir}"
	local index last=$(( ${#parts[@]} - 1 ))
	for index in "${!parts[@]}"; do
		part="${parts[${index}]}"
		node="${node}/${part}"
		[ -L "${node}" ] && return 1
		[ -e "${node}" ] || continue
		if [ "${index}" -lt "${last}" ]; then
			[ -d "${node}" ] || return 1
		else
			[ -f "${node}" ] || return 1
		fi
	done
	return 0
}

_ai_engine_skill_staging_log_path()
{
	printf '%s' "${1:-}" | tr -c 'A-Za-z0-9._/-' '_' | cut -c1-200
}

_ai_engine_skill_staging_paths()
{
	# Prints the granted .claude/skills paths, one per line, from the trusted
	# automation-path grant snapshot implement.yml writes
	# (files_touched_scope_guard.py --emit-automation-grant). Anything but a
	# valid, trusted, exact grant for ISSUE_NUMBER prints nothing.
	local workdir="${1:-}" grant_file rel
	grant_file="${AUTOMATION_PATH_GRANT_FILE:-${RUNTIME_DIR:-/nonexistent}/automation_path_grant.json}"
	[ -f "${grant_file}" ] && [ ! -L "${grant_file}" ] || return 0
	python3 -I -B -c '
import json, re, sys
grant_file, issue, limit = sys.argv[1], sys.argv[2], int(sys.argv[3])
try:
	with open(grant_file, encoding="utf-8") as handle:
		grant = json.load(handle)
except (OSError, ValueError):
	sys.exit(0)
if not isinstance(grant, dict) or grant.get("schema_version") != "automation_path_grant.v1":
	sys.exit(0)
if grant.get("trusted") is not True or type(grant.get("open", False)) is not bool or grant.get("open", False) is True:
	sys.exit(0)
if not issue.isdecimal() or type(grant.get("issue_number")) is not int or grant["issue_number"] != int(issue):
	sys.exit(0)
paths = grant.get("paths")
if not isinstance(paths, list):
	sys.exit(0)
pattern = re.compile(r"\.claude/skills/[A-Za-z0-9._/-]+")
found = set()
for path in paths:
	if not isinstance(path, str) or not pattern.fullmatch(path) or path.endswith("/"):
		continue
	if any(segment in ("", ".", "..") for segment in path.split("/")):
		continue
	found.add(path)
for path in sorted(found)[:limit]:
	print(path)
if len(found) > limit:
	# A sentinel no granted path can match (paths start with .claude/).
	print("#truncated=%d" % (len(found) - limit))
' "${grant_file}" "${ISSUE_NUMBER:-}" "${_AI_ENGINE_SKILL_STAGING_MAX}" 2>/dev/null | while IFS= read -r rel; do
		case "${rel}" in
			'#truncated='*)
				# Granted paths past the cap are not staged; say so instead of
				# dropping them silently.
				[[ "${rel#\#truncated=}" =~ ^[0-9]+$ ]] \
					&& echo "::warning::CLAUDE_SKILL_STAGING truncated=${rel#\#truncated=} max=${_AI_ENGINE_SKILL_STAGING_MAX}" >&2
				continue
				;;
		esac
		if _ai_engine_skill_staging_path_ok "${rel}" && _ai_engine_skill_staging_safe_target "${workdir}" "${rel}"; then
			printf '%s\n' "${rel}"
		fi
	done
	return 0
}

_ai_engine_skill_staging_on_signal()
{
	# INT/TERM while staged (for example the per-attempt `timeout` of
	# codex_thread_reuse.sh): run the normal copy-back, as the isolated
	# runner transfers every other edit of an interrupted attempt, then
	# restore the caller's traps and re-raise the signal.
	local sig="${1:-TERM}" finished=false
	if [ -n "${_AI_ENGINE_SKILL_STAGING_ACTIVE}" ]; then
		_AI_ENGINE_SKILL_STAGING_INTERRUPTED="true"
		# finish restores the caller's traps itself and clears ACTIVE.
		_ai_engine_skill_staging_finish "${_AI_ENGINE_SKILL_STAGING_ROLE}" "${_AI_ENGINE_SKILL_STAGING_WORKDIR}" "${_AI_ENGINE_SKILL_STAGING_RUN_DIR}" || true
		_AI_ENGINE_SKILL_STAGING_INTERRUPTED="false"
		[ -z "${_AI_ENGINE_SKILL_STAGING_ACTIVE}" ] && finished=true
	fi
	if [ "${finished}" != "true" ]; then
		# finish skipped a mismatched directory; never leave it behind.
		[ -z "${_AI_ENGINE_SKILL_STAGING_ACTIVE}" ] \
			|| rm -rf -- "${_AI_ENGINE_SKILL_STAGING_ACTIVE}" 2>/dev/null || true
		_ai_engine_skill_staging_restore_traps
	fi
	kill -s "${sig}" "${BASHPID}"
}

_ai_engine_skill_staging_restore_traps()
{
	_AI_ENGINE_SKILL_STAGING_ACTIVE=""
	if [ -n "${_AI_ENGINE_SKILL_STAGING_PREV_INT}" ]; then
		eval "${_AI_ENGINE_SKILL_STAGING_PREV_INT}"
	else
		trap - INT
	fi
	if [ -n "${_AI_ENGINE_SKILL_STAGING_PREV_TERM}" ]; then
		eval "${_AI_ENGINE_SKILL_STAGING_PREV_TERM}"
	else
		trap - TERM
	fi
	_AI_ENGINE_SKILL_STAGING_PREV_INT=""
	_AI_ENGINE_SKILL_STAGING_PREV_TERM=""
}

_ai_engine_skill_staging_prepare()
{
	# Sets _AI_ENGINE_SKILL_STAGING_PROMPT_FILE (the prompt claude_run feeds)
	# and, when anything is staged, _AI_ENGINE_SKILL_STAGING_ACTIVE. Must run
	# in the caller's shell (not $(...)): it installs INT/TERM traps there.
	local role="${1:-}" workdir="${2:-}" run_dir="${3:-}" prompt_file="${4:-}" profile="${5:-}"
	_AI_ENGINE_SKILL_STAGING_PROMPT_FILE="${prompt_file}"
	_AI_ENGINE_SKILL_STAGING_ACTIVE=""
	_ai_engine_skill_staging_enabled || return 0
	[ "${profile}" = "write" ] || return 0
	# files_touched_scope_guard.py rejects every .claude/ path unless
	# ALLOW_WORKFLOW_EDITS is true; staging then would only fail late.
	[ "${ALLOW_WORKFLOW_EDITS:-false}" = "true" ] || return 0
	local eligible=false candidate
	for candidate in "${_AI_ENGINE_SKILL_STAGING_ROLES[@]}"; do
		[ "${candidate}" = "${role}" ] && eligible=true
	done
	[ "${eligible}" = "true" ] || return 0
	local ai_dir="${workdir}/.ai" staging="${workdir}/${_AI_ENGINE_SKILL_STAGING_REL}"
	if [ -L "${ai_dir}" ] || { [ -e "${ai_dir}" ] && [ ! -d "${ai_dir}" ]; }; then
		echo "CLAUDE_SKILL_STAGING outcome=refused paths=0 role=${role} reason=unsafe_staging_root" >&2
		return 0
	fi
	local created_ai=false
	[ -d "${ai_dir}" ] || created_ai=true
	# A leftover from a killed run is never reused or copied back.
	rm -rf -- "${staging}" 2>/dev/null || true
	local -a staged=()
	local rel
	while IFS= read -r rel; do
		[ -n "${rel}" ] && staged+=("${rel}")
	done < <(_ai_engine_skill_staging_paths "${workdir}")
	if [ "${#staged[@]}" -eq 0 ]; then
		if [ "${created_ai}" = "true" ]; then
			rmdir -- "${ai_dir}" 2>/dev/null || true
		fi
		echo "CLAUDE_SKILL_STAGING outcome=none paths=0 role=${role} reason=no_granted_paths" >&2
		return 0
	fi
	local list_file="${run_dir}/skill-staging.list" sums_file="${run_dir}/skill-staging.sha256"
	local staged_prompt="${run_dir}/prompt-skill-staging.txt" dest sum
	if ! : > "${list_file}" || ! : > "${sums_file}"; then
		echo "CLAUDE_SKILL_STAGING outcome=refused paths=0 role=${role} reason=list_write_failed" >&2
		return 0
	fi
	_AI_ENGINE_SKILL_STAGING_ROLE="${role}"
	_AI_ENGINE_SKILL_STAGING_CREATED_AI="${created_ai}"
	_AI_ENGINE_SKILL_STAGING_WORKDIR="${workdir}"
	_AI_ENGINE_SKILL_STAGING_RUN_DIR="${run_dir}"
	_AI_ENGINE_SKILL_STAGING_INTERRUPTED="false"
	_AI_ENGINE_SKILL_STAGING_PREV_INT="$(trap -p INT)"
	_AI_ENGINE_SKILL_STAGING_PREV_TERM="$(trap -p TERM)"
	_AI_ENGINE_SKILL_STAGING_ACTIVE="${staging}"
	trap '_ai_engine_skill_staging_on_signal INT' INT
	trap '_ai_engine_skill_staging_on_signal TERM' TERM
	for rel in "${staged[@]}"; do
		# A SIGKILL between finish's mktemp and mv leaves a copy-back temp file
		# next to the real target (the path already passed safe_target). A
		# match the grant itself names is real content, never a leftover.
		local stale_entry stale_rel stale_granted granted_rel
		while IFS= read -r -d '' stale_entry; do
			stale_rel="${stale_entry#"${workdir}/"}"
			stale_granted=false
			for granted_rel in "${staged[@]}"; do
				[ "${granted_rel}" = "${stale_rel}" ] && stale_granted=true
			done
			# finish's mktemp leftovers are never tracked; committed content is
			# not a leftover (git missing or no repo: best-effort removal).
			[ "${stale_granted}" = "true" ] \
				|| GIT_LITERAL_PATHSPECS=1 git -C "${workdir}" ls-files --error-unmatch -- "${stale_rel}" >/dev/null 2>&1 \
				|| rm -f -- "${stale_entry}" 2>/dev/null || true
		done < <(find "$(dirname -- "${workdir}/${rel}")" -maxdepth 1 -type f -name '.claude-skill-staging.????????' -print0 2>/dev/null)
		dest="${staging}/${rel}"
		mkdir -p -- "$(dirname -- "${dest}")" || continue
		if [ -f "${workdir}/${rel}" ]; then
			cp -p -- "${workdir}/${rel}" "${dest}" || continue
			sum="$(sha256sum -- "${dest}" | cut -d' ' -f1)" || continue
		else
			sum="absent"
		fi
		printf '%s\n' "${rel}" >> "${list_file}"
		printf '%s\t%s\n' "${sum}" "${rel}" >> "${sums_file}"
	done
	# shellcheck disable=SC2016  # the backticks are Markdown, not expansions
	{
		printf '## Granted .claude/skills files (staging)\n\n'
		printf 'Edit and Write are denied under `.claude/` in this run. The issue'"'"'s files_touched grant names the files below, so each has a staged copy. Change the staged copy (left), never the real path (right); after the run only these staged copies are copied back to their real paths. To create a new granted file, write it at its staged path. Any other file under `%s/` is discarded, and deleting a staged copy does not delete the real file.\n\n' "${_AI_ENGINE_SKILL_STAGING_REL}"
		while IFS= read -r rel; do
			printf -- '- `%s/%s` -> `%s`\n' "${_AI_ENGINE_SKILL_STAGING_REL}" "${rel}" "${rel}"
		done < "${list_file}"
		printf '\n---\n\n'
		cat -- "${prompt_file}"
	} > "${staged_prompt}" && _AI_ENGINE_SKILL_STAGING_PROMPT_FILE="${staged_prompt}"
	return 0
}

_ai_engine_skill_staging_finish()
{
	# Copies back changed staged copies of the listed paths only, refuses
	# every other staged entry, removes the staging directory and logs one
	# CLAUDE_SKILL_STAGING line. A no-op when prepare staged nothing.
	local role="${1:-}" workdir="${2:-}" run_dir="${3:-}"
	local staging="${workdir}/${_AI_ENGINE_SKILL_STAGING_REL}"
	if [ -z "${_AI_ENGINE_SKILL_STAGING_ACTIVE}" ] || [ "${_AI_ENGINE_SKILL_STAGING_ACTIVE}" != "${staging}" ]; then
		return 0
	fi
	# Prepare checked .ai once; a symlink swapped in since then is neither
	# read from nor removed through.
	if [ -L "${workdir}/.ai" ]; then
		_ai_engine_skill_staging_restore_traps
		echo "CLAUDE_SKILL_STAGING outcome=refused paths=0 role=${role} reason=unsafe_staging_root" >&2
		return 0
	fi
	local list_file="${run_dir}/skill-staging.list" sums_file="${run_dir}/skill-staging.sha256"
	local -a granted=()
	local line
	if [ -f "${list_file}" ]; then
		while IFS= read -r line; do
			[ -n "${line}" ] && granted+=("${line}")
		done < "${list_file}"
	fi
	local copied=0 refused=0 entry rel ok listed original current target target_dir tmp mode
	if [ -d "${staging}" ] && [ ! -L "${staging}" ]; then
		while IFS= read -r -d '' entry; do
			rel="${entry#"${staging}/"}"
			ok=false
			listed=false
			if _ai_engine_skill_staging_path_ok "${rel}"; then
				for line in "${granted[@]}"; do
					[ "${line}" = "${rel}" ] && listed=true
				done
			fi
			if [ "${listed}" = "true" ] && [ -f "${entry}" ] && [ ! -L "${entry}" ] \
				&& _ai_engine_skill_staging_safe_target "${workdir}" "${rel}"; then
				ok=true
			fi
			if [ "${ok}" != "true" ]; then
				refused=$((refused + 1))
				echo "::warning::CLAUDE_SKILL_STAGING refused path=$(_ai_engine_skill_staging_log_path "${rel}")" >&2
				continue
			fi
			# Unchanged since staging: leave the real file (and any edit the
			# run made to it by other means) alone.
			original="$(awk -F '\t' -v p="${rel}" '$2 == p { print $1; exit }' "${sums_file}" 2>/dev/null)" || original=""
			current="$(sha256sum -- "${entry}" | cut -d' ' -f1)" || current=""
			if [ -n "${original}" ] && [ "${original}" = "${current}" ]; then
				continue
			fi
			target="${workdir}/${rel}"
			if [ -f "${target}" ] && cmp -s -- "${entry}" "${target}"; then
				continue
			fi
			target_dir="$(dirname -- "${target}")"
			mode=644
			if [ -f "${target}" ]; then
				mode="$(stat -c '%a' -- "${target}" 2>/dev/null)" || mode=644
			fi
			[[ "${mode}" =~ ^[0-7]{3,4}$ ]] || mode=644
			if mkdir -p -- "${target_dir}" && _ai_engine_skill_staging_safe_target "${workdir}" "${rel}" \
				&& tmp="$(mktemp "${target_dir}/.claude-skill-staging.XXXXXXXX")"; then
				if cp -- "${entry}" "${tmp}" && chmod "${mode}" -- "${tmp}" && mv -f -- "${tmp}" "${target}"; then
					copied=$((copied + 1))
					continue
				fi
				rm -f -- "${tmp}" 2>/dev/null || true
			fi
			refused=$((refused + 1))
			echo "::warning::CLAUDE_SKILL_STAGING refused path=$(_ai_engine_skill_staging_log_path "${rel}") reason=copy_failed" >&2
		done < <(find "${staging}" -mindepth 1 ! -type d -print0 2>/dev/null)
	fi
	rm -rf -- "${staging}" 2>/dev/null || true
	if [ "${_AI_ENGINE_SKILL_STAGING_CREATED_AI}" = "true" ]; then
		rmdir -- "${workdir}/.ai" 2>/dev/null || true
	fi
	_ai_engine_skill_staging_restore_traps
	local outcome="none" suffix=""
	[ "${copied}" -gt 0 ] && outcome="copied"
	if [ "${refused}" -gt 0 ]; then
		outcome="refused"
		suffix=" refused=${refused}"
	fi
	if [ "${_AI_ENGINE_SKILL_STAGING_INTERRUPTED}" = "true" ]; then
		suffix="${suffix} reason=interrupted"
		_AI_ENGINE_SKILL_STAGING_INTERRUPTED="false"
	fi
	echo "CLAUDE_SKILL_STAGING outcome=${outcome} paths=${copied} role=${role}${suffix}" >&2
	return 0
}

claude_run()
{
	local role="${1:-}" prompt_file="${2:-}" out_file="${3:-}" workdir="${4:-}" session_id="${5:-}"
	if ! _ai_engine_valid_role "${role}" || [ ! -s "${prompt_file}" ] || [ -z "${out_file}" ] || [ ! -d "${workdir}" ]; then
		echo "::error::claude_run: usage: claude_run <role> <prompt_file> <out_file> <workdir> [session_id]" >&2
		return 2
	fi
	local sandbox_only_role
	for sandbox_only_role in "${_AI_ENGINE_SANDBOX_ONLY_ROLES[@]}"; do
		if [ "${role}" = "${sandbox_only_role}" ]; then
			ai_engine_fallback "${role}" host_run_forbidden
			return "${AI_ENGINE_FALLBACK_EXIT}"
		fi
	done
	# The run changes into <workdir>; every path must survive that.
	workdir="$(cd "${workdir}" && pwd)" || return 2
	case "${prompt_file}" in /*) ;; *) prompt_file="${PWD}/${prompt_file}" ;; esac
	case "${out_file}" in /*) ;; *) out_file="${PWD}/${out_file}" ;; esac
	if [ -n "${session_id}" ] && ! [[ "${session_id}" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]]; then
		echo "::error::claude_run: session_id must be a lower-case UUID" >&2
		return 2
	fi
	# The CLI runs in the credential-free container of codex_isolated_exec.sh
	# (CLAUDE.md answer Q16 A), never on the runner: the job's GH_TOKEN,
	# OpenRouter key and checkout never reach it.
	local isolated_exec="${_AI_ENGINE_DIR}/codex_isolated_exec.sh"
	if [ ! -f "${isolated_exec}" ] || [ -L "${isolated_exec}" ]; then
		ai_engine_fallback "${role}" support_missing
		return "${AI_ENGINE_FALLBACK_EXIT}"
	fi

	local resolved model effort profile hide_claude_md instructions guard_hook cli_version probe_model
	if ! resolved="$(_ai_engine_py resolve --role "${role}" --model-hint "${AI_ENGINE_MODEL_HINT:-}" --effort-hint "${AI_ENGINE_EFFORT_HINT:-}")"; then
		ai_engine_fallback "${role}" resolve_failed
		return "${AI_ENGINE_FALLBACK_EXIT}"
	fi
	model="$(_ai_engine_json_field "${resolved}" model)"
	effort="$(_ai_engine_json_field "${resolved}" effort)"
	profile="$(_ai_engine_json_field "${resolved}" profile)"
	# Defense in depth: AI_ENGINE_READ_ONLY=true narrows even if resolve
	# changes; an inherited value only removes tools, never grants them.
	if [ "${AI_ENGINE_READ_ONLY:-false}" = "true" ]; then
		profile="read"
	fi
	# The role's capacity tier picks its account list; anything unexpected is
	# core, today's list.
	local tier tier_gate="unknown" tier_gates_line=""
	tier="$(_ai_engine_json_field "${resolved}" tier 2>/dev/null)" || tier="core"
	case "${tier}" in core|standard|utility) ;; *) tier="core" ;; esac
	# The gate only feeds the once-per-role AI_ENGINE_TIER line below.
	case " ${_AI_ENGINE_TIER_LOGGED_ROLES} " in
		*" ${role} "*) ;;
		*) tier_gates_line="$(_ai_engine_py tier-gates 2>/dev/null)" || tier_gates_line="" ;;
	esac
	if [[ " ${tier_gates_line} " =~ \ ${tier}=([0-9.]+)\  ]]; then
		tier_gate="${BASH_REMATCH[1]}"
	fi
	hide_claude_md="$(_ai_engine_py config --key hide_claude_md 2>/dev/null || echo false)"
	# Provider-side web search (config `web_search`, default on). A failed read
	# leaves it off: the relay then refuses the search tool as before.
	local claude_web_search
	claude_web_search="$(_ai_engine_py config --key web_search 2>/dev/null || echo false)"
	# Agent web fetch through the host web-broker (Refs #10805, P2).
	local claude_web_fetch
	claude_web_fetch="$(web_egress_fetch_decide "${role}")"
	if ! instructions="$(_ai_engine_instructions_file "${claude_web_fetch}")"; then
		ai_engine_fallback "${role}" instructions_missing
		return "${AI_ENGINE_FALLBACK_EXIT}"
	fi
	if ! guard_hook="$(_ai_engine_py support-file --name guard-hook)" \
		|| ! cli_version="$(ai_engine_cli_version)" \
		|| ! probe_model="$(_ai_engine_py config --key probe_model)"; then
		ai_engine_fallback "${role}" policy_unavailable
		return "${AI_ENGINE_FALLBACK_EXIT}"
	fi
	# The helper accepts only an absolute, regular file (it copies it into
	# the container as /support/instructions.md).
	if ! instructions="$(realpath -e -- "${instructions}")" || [ ! -f "${instructions}" ]; then
		ai_engine_fallback "${role}" instructions_missing
		return "${AI_ENGINE_FALLBACK_EXIT}"
	fi

	local pool_dir
	pool_dir="$(ai_engine_pool_dir)"
	local -a accounts=()
	local name
	while IFS= read -r name; do
		accounts+=("${name}")
	done < <(ai_engine_accounts "${tier}")
	case " ${_AI_ENGINE_TIER_LOGGED_ROLES} " in
		*" ${role} "*) ;;
		*)
			echo "AI_ENGINE_TIER role=${role} tier=${tier} gate=${tier_gate} accounts=${#accounts[@]}" >&2
			_AI_ENGINE_TIER_LOGGED_ROLES="${_AI_ENGINE_TIER_LOGGED_ROLES} ${role}"
			;;
	esac
	if [ "${#accounts[@]}" -eq 0 ]; then
		ai_engine_tier_fallback "${role}" "${tier}" "$(ai_engine_no_account_reason "${tier}")"
		return "${AI_ENGINE_FALLBACK_EXIT}"
	fi
	# The pool's token files must never reach the model's copy of <workdir>,
	# the mounted session store or an --include mount. CLAUDE_ENGINE_POOL_DIR and RUNNER_TEMP are
	# configurable, so the resolved paths are checked before any snapshot.
	# This fails closed with status 1, not the codex-fallback status 75: a
	# misconfigured pool is not ordinary Claude unavailability.
	if ! _ai_engine_pool_isolated "${pool_dir}" "${workdir}"; then
		echo "::error::claude_run: the Claude account pool overlaps the model workdir, the Claude session store or an include path; refusing to run ${role}." >&2
		echo "CLAUDE_POOL run role=${role} account=none outcome=refused reason=pool_overlap exit_code=1" >&2
		return 1
	fi

	local run_dir
	run_dir="$(mktemp -d "${RUNNER_TEMP:-/tmp}/claude-run-XXXXXXXX")" || return 1
	# The caller may read the transcripts (transcript-<NAME>.jsonl) after the run.
	# shellcheck disable=SC2034  # read by callers after claude_run returns
	AI_ENGINE_LAST_RUN_DIR="${run_dir}"
	# The workdir copy is mounted at the same absolute path, so the policy's
	# checkout paths match; the guard hook is copied to /support/guard.py.
	local -a settings_args=(settings --checkout "${workdir}" --out "${run_dir}/claude-settings.json" --profile "${profile}" --guard-hook /support/guard.py)
	[ "${ALLOW_WORKFLOW_EDITS:-false}" = "true" ] && settings_args+=(--allow-workflow-edits)
	[ "${claude_web_search}" = "true" ] && settings_args+=(--web-search)
	[ "${claude_web_fetch}" = "true" ] && settings_args+=(--web-fetch)
	if ! _ai_engine_py "${settings_args[@]}"; then
		ai_engine_fallback "${role}" policy_unavailable
		return "${AI_ENGINE_FALLBACK_EXIT}"
	fi
	# Granted .claude/skills paths get staged copies (issue #11012); a no-op
	# unless an implement write run has an exact trusted grant for them.
	_ai_engine_skill_staging_prepare "${role}" "${workdir}" "${run_dir}" "${prompt_file}" "${profile}" || true
	prompt_file="${_AI_ENGINE_SKILL_STAGING_PROMPT_FILE:-${prompt_file}}"
	local tools mode isolation_mode
	case "${profile}" in
		read) tools="Read,Grep,Glob"; mode="dontAsk"; isolation_mode="read-only" ;;
		# An explicit list, not "default": the default set loads ~35 tools whose
		# descriptions push a no-op start-up past the 25,000-token context gate.
		# Keep in sync with PROFILE_TOOLS["write"] in claude_engine.py.
		*) tools="Read,Grep,Glob,Bash,Edit,Write"; mode="bypassPermissions"; isolation_mode="workspace" ;;
	esac
	# CLAUDE_WEB_SEARCH_TOOL in claude_engine.py; the relay flag below admits it.
	[ "${claude_web_search}" = "true" ] && tools+=",WebSearch"
	# CLAUDE_WEB_FETCH_TOOL; the isolation helper removes it again when the
	# web-broker cannot start (WEB_EGRESS outcome=skipped).
	[ "${claude_web_fetch}" = "true" ] && tools+=",WebFetch"
	# The CLI's session store (~/.claude) lives outside the container so a
	# later claude_run in the same job can resume the session (answer Q18 A).
	local claude_home
	claude_home="$(ai_engine_claude_home)"
	local -a isolation_args=(run --engine claude --mode "${isolation_mode}" --workdir "${workdir}"
		--claude-models "${model},${probe_model}" --claude-cli-version "${cli_version}"
		--claude-settings "${run_dir}/claude-settings.json" --claude-guard-hook "${guard_hook}"
		--claude-instructions "${instructions}" --claude-home "${claude_home}")
	# The container copy leaves CLAUDE.md out and never writes one back; the
	# host file is never moved (answer Q19 A).
	[ "${hide_claude_md}" = "true" ] && isolation_args+=(--hide-claude-md)
	[ "${claude_web_search}" = "true" ] && isolation_args+=(--claude-web-search)
	[ "${claude_web_fetch}" = "true" ] && isolation_args+=(--claude-web-fetch)
	local include_path
	while IFS= read -r include_path; do
		if [ -n "${include_path}" ]; then
			isolation_args+=(--include "${include_path}")
		fi
	done <<< "${AI_ENGINE_INCLUDE_PATHS:-}"
	# Implement prepares one workspace sandbox per job with the project's
	# dependencies preinstalled (codex_isolated_exec.sh prepare --deps); a
	# write role in that job reuses it, as the codex attempts do.
	if [ "${isolation_mode}" = "workspace" ] && [ -n "${CODEX_ISOLATED_ROOT:-}" ] && [ "${CODEX_ISOLATED_MODE:-}" = "workspace" ]; then
		isolation_args+=(--root "${CODEX_ISOLATED_ROOT}")
	fi

	local rc=0
	# Subshell exit codes 76 (isolation unavailable), 78 (every account
	# failed, not all on usage limits) and 79 (every account crashed before
	# any model call, issue #11138) are private sentinels mapped below;
	# they are not the public exit 76 of a refused fallback.
	(
		trap 'exit 130' INT
		trap 'exit 143' TERM
		# Tags the web egress records (web_egress_launch.sh).
		export WEB_EGRESS_ROLE="${role}"
		all_usage_limit=true
		all_account_crash=true
		for name in "${accounts[@]}"; do
			token_file="${pool_dir}/tokens/${name}"
			session_args=()
			if [ -n "${session_id}" ]; then
				if compgen -G "${claude_home}/projects/*/${session_id}.jsonl" >/dev/null; then
					session_args=(--resume "${session_id}")
				else
					session_args=(--session-id "${session_id}")
				fi
			fi
			transcript="${run_dir}/transcript-${name}.jsonl"
			stderr_file="${run_dir}/stderr-${name}.txt"
			# The token file is read only by the host relay the helper starts.
			cmd=(bash "${isolated_exec}" "${isolation_args[@]}" --claude-token-file "${token_file}" --
				-p --model "${model}" --effort "${effort}"
				--system-prompt-file /support/instructions.md
				--setting-sources "" --settings /support/settings.json
				--strict-mcp-config --disable-slash-commands
				--exclude-dynamic-system-prompt-sections
				--tools "${tools}" --permission-mode "${mode}"
				--output-format stream-json --verbose "${session_args[@]}")
			attempt_rc=0
			if [ -f "${_AI_ENGINE_DIR}/codex_stall_guard.sh" ]; then
				bash "${_AI_ENGINE_DIR}/codex_stall_guard.sh" --phase "${role,,}" --engine claude \
					--stdout-file "${transcript}" --stderr-file "${stderr_file}" -- "${cmd[@]}" < "${prompt_file}" || attempt_rc=$?
			else
				"${cmd[@]}" < "${prompt_file}" > "${transcript}" 2> "${stderr_file}" || attempt_rc=$?
			fi
			# The isolation helper's web egress lines (started, skipped,
			# collected; Refs #10805) reach the job log; the rest stays private.
			grep -E '^WEB_EGRESS ' "${stderr_file}" >&2 2>/dev/null || true
			case "${attempt_rc}" in
				75)
					# No Docker or no image: no account can run (answer Q20 A).
					# The helper's reason (and any image build output) goes to the job log.
					tail -n 30 "${stderr_file}" >&2 2>/dev/null || true
					echo "CLAUDE_POOL run role=${role} account=${name} outcome=unavailable reason=isolation_unavailable exit_code=${attempt_rc}" >&2
					exit 76
					;;
				73)
					echo "CLAUDE_POOL run role=${role} account=${name} outcome=crashed reason=relay_unavailable exit_code=${attempt_rc}" >&2
					all_usage_limit=false
					all_account_crash=false
					continue
					;;
			esac
			verdict="$(_ai_engine_py classify --transcript "${transcript}" --exit-code "${attempt_rc}")" || verdict='{"outcome":"crashed","reason":"classify_failed"}'
			outcome="$(_ai_engine_json_field "${verdict}" outcome)"
			reason="$(_ai_engine_json_field "${verdict}" reason)"
			echo "CLAUDE_POOL run role=${role} account=${name} outcome=${outcome} reason=${reason} exit_code=${attempt_rc}" >&2
			case "${outcome}" in
				success)
					_ai_engine_py extract --transcript "${transcript}" --out "${out_file}" >&2 || exit 1
					ln -s -- "transcript-${name}.jsonl" "${run_dir}/successful-transcript.jsonl" || exit 1
					exit 0
					;;
				usage_limit)
					all_account_crash=false
					continue
					;;
				auth_failed)
					all_usage_limit=false
					all_account_crash=false
					continue
					;;
				timeout)
					exit 124
					;;
				prompt_too_long)
					# Issue #11177: the same prompt fails on every account, so
					# stop here. Only digits from the verdict reach the marker.
					_ai_engine_py extract --transcript "${transcript}" --out "${out_file}" >&2 || true
					if [ -n "${AI_ENGINE_PROMPT_TOO_LONG_FILE:-}" ] && [ ! -L "${AI_ENGINE_PROMPT_TOO_LONG_FILE}" ]; then
						prompt_tokens="$(_ai_engine_json_field "${verdict}" prompt_tokens 2>/dev/null)" || prompt_tokens=""
						prompt_limit="$(_ai_engine_json_field "${verdict}" prompt_limit 2>/dev/null)" || prompt_limit=""
						[[ "${prompt_tokens}" =~ ^[0-9]{1,12}$ ]] || prompt_tokens=unknown
						[[ "${prompt_limit}" =~ ^[0-9]{1,12}$ ]] || prompt_limit=unknown
						printf 'tokens=%s limit=%s\n' "${prompt_tokens}" "${prompt_limit}" > "${AI_ENGINE_PROMPT_TOO_LONG_FILE}" 2>/dev/null || true
					fi
					exit 1
					;;
				*)
					account_crash="$(_ai_engine_json_field "${verdict}" account_crash 2>/dev/null)" || account_crash="False"
					if [ "${account_crash}" = "True" ]; then
						# Issue #11138: an API error before any model call (no
						# turns, no tokens) belongs to this account; try the next
						# one. Its result goes to its own file, never out_file.
						crash_result_file="${run_dir}/crash-result-${name}.txt"
						if _ai_engine_py extract --transcript "${transcript}" --out "${crash_result_file}" >/dev/null 2>&1; then
							_ai_engine_crash_detail "${role}" "${name}" "${attempt_rc}" next_account "${crash_result_file}"
						else
							_ai_engine_crash_detail "${role}" "${name}" "${attempt_rc}" next_account ""
						fi
						all_usage_limit=false
						continue
					fi
					# Keep whatever the run produced for the role's own diagnostics.
					if _ai_engine_py extract --transcript "${transcript}" --out "${out_file}" >&2; then
						_ai_engine_crash_detail "${role}" "${name}" "${attempt_rc}" stop "${out_file}"
					else
						_ai_engine_crash_detail "${role}" "${name}" "${attempt_rc}" stop ""
					fi
					exit 1
					;;
			esac
		done
		# Every account crashed before any model call (issue #11138).
		[ "${all_account_crash}" = "true" ] && exit 79
		# Every account at its usage limit is the capacity reason (D1).
		[ "${all_usage_limit}" = "true" ] && exit "${_AI_ENGINE_EXIT_FALLBACK}"
		exit 78
	) || rc=$?
	# Copy back granted skill edits and remove the staging directory on every
	# outcome, before a fallback hands over to codex.
	_ai_engine_skill_staging_finish "${role}" "${workdir}" "${run_dir}" || true
	case "${rc}" in
		76)
			ai_engine_fallback "${role}" isolation_unavailable
			return "${AI_ENGINE_FALLBACK_EXIT}"
			;;
		75)
			# A standard or utility list used up while the core list still has
			# an account outside it: only that tier is out of capacity, so no
			# wait record opens the pool-wide tracker (as ai_engine_tier_fallback).
			local core_name core_outside=false
			if [ "${tier}" != "core" ]; then
				while IFS= read -r core_name; do
					case " ${accounts[*]} " in
						*" ${core_name} "*) ;;
						*) core_outside=true ;;
					esac
				done < <(ai_engine_accounts core 2>/dev/null)
			fi
			if [ "${core_outside}" = "true" ]; then
				CLAUDE_POOL_CAPACITY_WAIT_ENABLED=false ai_engine_fallback "${role}" all_usage_limit
			else
				ai_engine_fallback "${role}" all_usage_limit
			fi
			return "${AI_ENGINE_FALLBACK_EXIT}"
			;;
		78)
			ai_engine_fallback "${role}" all_accounts_failed
			return "${AI_ENGINE_FALLBACK_EXIT}"
			;;
		79)
			# non_capacity like all_accounts_failed: refused (76) under the
			# default policy, codex (75) under `always`, never a capacity wait.
			ai_engine_fallback "${role}" all_accounts_crashed
			return "${AI_ENGINE_FALLBACK_EXIT}"
			;;
	esac
	return "${rc}"
}

# Engine support files a trusted root needs (ai_engine_stage_support). The
# isolation helper resolves its own support files from its directory, so they
# sit next to it.
readonly -a _AI_ENGINE_SUPPORT_REQUIRED=(
	scripts/ai_engine.sh
	scripts/claude_engine.py
	scripts/claude_anthropic_relay.py
	scripts/claude_settings.json.tmpl
	scripts/codex_isolated_exec.sh
	scripts/codex_isolated_workspace.py
	scripts/clarify_openrouter_broker.py
	scripts/write_codex_config.sh
	scripts/codex_model_catalog.json
	scripts/codex_stall_guard.sh
	scripts/codex_heartbeat.sh
	.claude/hooks/gh_api_write_guard.py
	.github/ai/claude_engine.json
	unattended_system_instructions.md
)
readonly -a _AI_ENGINE_SUPPORT_OPTIONAL=(
	scripts/dependency_registry_proxy.py
	scripts/tg_helpers.sh
	scripts/web_egress_config.py
	scripts/web_egress_launch.sh
	.github/ai/web_egress_allowlist.json
	.github/ai/web_egress_probation.json
	.github/ai/web_egress_denylist.json
)

ai_engine_stage_support()
{
	local source_root="${1:-}" dest_root="${2:-}" rel src mode optional
	if [ -z "${source_root}" ] || [ -z "${dest_root}" ] || [ ! -d "${source_root}" ]; then
		echo "::warning::AI engine: support staging failed reason=usage file=" >&2
		return 1
	fi
	if [ -L "${dest_root}" ]; then
		echo "::warning::AI engine: support staging failed reason=symlink file=<dest_root>" >&2
		return 1
	fi
	rm -rf -- "${dest_root}"
	for optional in false true; do
		local -a list=("${_AI_ENGINE_SUPPORT_REQUIRED[@]}")
		[ "${optional}" = "true" ] && list=("${_AI_ENGINE_SUPPORT_OPTIONAL[@]}")
		for rel in "${list[@]}"; do
			src="${source_root}/${rel}"
			if [ -L "${src}" ]; then
				echo "::warning::AI engine: support staging failed reason=symlink file=${rel}" >&2
				rm -rf -- "${dest_root}"
				return 1
			fi
			if [ ! -e "${src}" ] && [ "${optional}" = "true" ]; then
				continue
			fi
			if [ ! -f "${src}" ]; then
				echo "::warning::AI engine: support staging failed reason=missing file=${rel}" >&2
				rm -rf -- "${dest_root}"
				return 1
			fi
			mode=0644
			case "${rel}" in *.sh) mode=0755 ;; esac
			if ! install -D -m "${mode}" "${src}" "${dest_root}/${rel}"; then
				echo "::warning::AI engine: support staging failed reason=copy file=${rel}" >&2
				rm -rf -- "${dest_root}"
				return 1
			fi
		done
	done
	return 0
}

claude_run_selected()
{
	local usage="claude_run_selected <role> <prompt_file> <out_file> <workdir> [--codex-stdio] -- <codex command...>"
	if [ "$#" -lt 5 ]; then
		echo "::error::claude_run_selected: usage: ${usage}" >&2
		return 2
	fi
	local role="$1" prompt_file="$2" out_file="$3" workdir="$4" codex_stdio="false"
	shift 4
	if [ "${1:-}" = "--codex-stdio" ]; then
		codex_stdio="true"
		shift
	fi
	if [ "${1:-}" != "--" ]; then
		echo "::error::claude_run_selected: usage: ${usage}" >&2
		return 2
	fi
	shift
	if [ "$#" -eq 0 ] || ! _ai_engine_valid_role "${role}" || [ ! -s "${prompt_file}" ] || [ -z "${out_file}" ] || [ ! -d "${workdir}" ]; then
		echo "::error::claude_run_selected: usage: ${usage}" >&2
		return 2
	fi
	# The trusted root this file was sourced from supplies the engine config,
	# guard hook and instructions for both the selection and the run.
	local engine_root engine rc=0
	engine_root="$(cd "${_AI_ENGINE_DIR}/.." && pwd)" || return 2
	engine="$(SUPPORT_ROOT_DIR="${engine_root}" ai_engine_for_role "${role}")" || engine="codex"
	AI_ENGINE_LAST_SELECTED="codex"
	if [ "${engine}" = "claude" ]; then
		AI_ENGINE_LAST_SELECTED="claude"
		local instructions="${engine_root}/unattended_system_instructions.md"
		[ -f "${instructions}" ] || instructions="${SUPPORT_INSTRUCTIONS_FILE:-}"
		local heartbeat="${_AI_ENGINE_DIR}/codex_heartbeat.sh"
		case "${CODEX_HEARTBEAT_ENABLED:-1}" in
			0|false|FALSE|no|off) heartbeat="" ;;
		esac
		if [ -n "${heartbeat}" ] && [ -f "${heartbeat}" ] && [ ! -L "${heartbeat}" ]; then
			AI_ENGINE_READ_ONLY=true SUPPORT_ROOT_DIR="${engine_root}" SUPPORT_INSTRUCTIONS_FILE="${instructions}" \
				bash "${heartbeat}" --phase "${role,,}" --engine claude -- \
				bash -c 'source "$0"; claude_run "$@"' "${_AI_ENGINE_DIR}/ai_engine.sh" \
				"${role}" "${prompt_file}" "${out_file}" "${workdir}" || rc=$?
		else
			AI_ENGINE_READ_ONLY=true SUPPORT_ROOT_DIR="${engine_root}" SUPPORT_INSTRUCTIONS_FILE="${instructions}" \
				claude_run "${role}" "${prompt_file}" "${out_file}" "${workdir}" || rc=$?
		fi
		# Only 75 runs codex; 76 (refused) and 80 (capacity wait) are returned.
		if [ "${rc}" -ne "${_AI_ENGINE_EXIT_FALLBACK}" ]; then
			return "${rc}"
		fi
		# claude_run already logged AI_ENGINE_FALLBACK: run the codex command.
		AI_ENGINE_LAST_SELECTED="claude->codex"
		rc=0
	fi
	if [ "${codex_stdio}" = "true" ]; then
		"$@" < "${prompt_file}" > "${out_file}" || rc=$?
	else
		"$@" || rc=$?
	fi
	return "${rc}"
}
