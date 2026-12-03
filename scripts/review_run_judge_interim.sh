#!/usr/bin/env bash
set -euo pipefail

# Resolve support helpers from this script's own directory unless the
# workflow passed an absolute SUPPORT_SCRIPTS_DIR: a relative default resolves
# against the PR checkout, whose copies of the sandbox and engine helpers are
# untrusted (finding review-interim-judge-host-opencode).
_self_dir="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
if [[ "${SUPPORT_SCRIPTS_DIR:-}" != /* ]]; then
	echo "::warning::review_run_judge_interim: SUPPORT_SCRIPTS_DIR is unset or not absolute; using this script's own directory." >&2
	SUPPORT_SCRIPTS_DIR="${_self_dir}"
fi
if [ -z "${SUPPORT_ROOT_DIR:-}" ]; then
	if [ "$(basename "${SUPPORT_SCRIPTS_DIR}")" = "scripts" ]; then
		SUPPORT_ROOT_DIR="$(dirname "${SUPPORT_SCRIPTS_DIR}")"
	else
		SUPPORT_ROOT_DIR="${SUPPORT_SCRIPTS_DIR}"
	fi
fi
SUPPORT_PROMPTS_DIR="${SUPPORT_PROMPTS_DIR:-${SUPPORT_ROOT_DIR}/prompts}"
RUNTIME_DIR="${RUNTIME_DIR:-/tmp/review-judge-interim-${RANDOM}}"
mkdir -p "${RUNTIME_DIR}"

judge_interim_log_ok()
{
	printf 'JUDGE_INTERIM_PASS_OK round=%s head_sha=%s remaining=%s path=%s\n' \
		"$1" "$2" "$3" "$4"
}

judge_interim_log_fail()
{
	printf 'JUDGE_INTERIM_PASS_FAIL reason=%s round=%s path=%s\n' \
		"$1" "$2" "$3"
}

extract_and_validate_judge_interim_json()
{
	local src="$1"
	local dst="$2"
	local expected_round="$3"
	local expected_head_sha="$4"

	PYTHONDONTWRITEBYTECODE=1 python3 - "${src}" "${dst}" "${expected_round}" "${expected_head_sha}" <<'PY'
import json
import re
import sys
from json import JSONDecoder, JSONDecodeError

src, dst, expected_round_raw, expected_head_sha = sys.argv[1:5]
expected_round = int(expected_round_raw)

try:
	with open(src, "r", encoding="utf-8", errors="replace") as handle:
		raw = handle.read()
except OSError:
	sys.exit(1)

if not raw.strip():
	sys.exit(1)


def load_candidates(text: str):
	candidates = []
	stripped = text.strip()
	if stripped:
		candidates.append(stripped)
	cleaned = re.sub(r"```(?:json)?\s*", "", text)
	cleaned = re.sub(r"```\s*$", "", cleaned, flags=re.MULTILINE).strip()
	if cleaned and cleaned != stripped:
		candidates.append(cleaned)
	decoder = JSONDecoder()
	index = -1
	while True:
		index = text.find("{", index + 1)
		if index == -1:
			break
		try:
			candidate, _ = decoder.raw_decode(text, index)
		except JSONDecodeError:
			continue
		candidates.append(candidate)
	return candidates


def squish(value, limit=None):
	text = re.sub(r"\s+", " ", str(value)).strip()
	if limit is not None and len(text) > limit:
		text = text[: max(limit - 3, 0)].rstrip() + "..."
	return text


def validate(candidate):
	if isinstance(candidate, str):
		candidate = json.loads(candidate)
	if not isinstance(candidate, dict):
		return None
	if "action" in candidate or "status" in candidate:
		return None
	if candidate.get("round") != expected_round:
		return None
	if candidate.get("head_sha") != expected_head_sha:
		return None
	remaining = candidate.get("remaining_issues")
	if not isinstance(remaining, list):
		return None
	normalized = []
	for issue in remaining:
		if not isinstance(issue, dict):
			return None
		required = {
			"id",
			"file",
			"line_start",
			"line_end",
			"symptom",
			"evidence_quote",
			"severity",
		}
		if not required.issubset(issue.keys()):
			return None
		line_start = issue.get("line_start")
		line_end = issue.get("line_end")
		if type(line_start) is not int or type(line_end) is not int:
			return None
		if line_start < 1 or line_end < line_start:
			return None
		severity = issue.get("severity")
		if severity not in {"must-fix", "nice-to-have"}:
			return None
		issue_id = issue.get("id")
		issue_file = issue.get("file")
		symptom = issue.get("symptom")
		evidence_quote = issue.get("evidence_quote")
		if not all(isinstance(value, str) for value in (issue_id, issue_file, symptom, evidence_quote)):
			return None
		issue_id = squish(issue_id)
		issue_file = squish(issue_file)
		symptom = squish(symptom)
		evidence_quote = squish(evidence_quote, 200)
		if not issue_id or not issue_file or not symptom or not evidence_quote:
			return None
		normalized.append(
			{
				"id": issue_id,
				"file": issue_file,
				"line_start": line_start,
				"line_end": line_end,
				"symptom": symptom,
				"evidence_quote": evidence_quote,
				"severity": severity,
			}
		)
	return {
		"round": expected_round,
		"head_sha": expected_head_sha,
		"remaining_issues": normalized,
	}


validated = None
for candidate in load_candidates(raw):
	try:
		validated = validate(candidate)
	except Exception:
		validated = None
	if validated is not None:
		break

if validated is None:
	sys.exit(1)

with open(dst, "w", encoding="utf-8") as handle:
	json.dump(validated, handle, indent=2)
	handle.write("\n")

print(len(validated["remaining_issues"]))
PY
}

PROMPT_TEMPLATE="${SUPPORT_PROMPTS_DIR}/mode-judge-interim.txt"
PR_NUMBER="${PR_NUMBER:-}"
CURRENT_HEAD_SHA="$(git rev-parse HEAD 2>/dev/null || true)"
if [ -z "${CURRENT_HEAD_SHA}" ]; then
	CURRENT_HEAD_SHA="${HEAD_SHA:-}"
fi

if [ -z "${PR_NUMBER}" ]; then
	judge_interim_log_fail "missing_pr_number" "0" ".ai/review_runtime/pr-unknown/round-unknown/judge_interim.json"
	exit 0
fi

if [[ ! "${PR_NUMBER}" =~ ^[0-9]+$ ]]; then
	judge_interim_log_fail "invalid_pr_number" "0" ".ai/review_runtime/pr-invalid/round-unknown/judge_interim.json"
	exit 0
fi

ROUND_NUMBER_BASE="${ROUND_NUMBER:-}"
if [[ "${ROUND_NUMBER_BASE}" =~ ^[0-9]+$ ]]; then
	CURRENT_ROUND="$((ROUND_NUMBER_BASE + 1))"
elif [[ "${AUTOFIX_ITERATION:-}" =~ ^[0-9]+$ ]]; then
	CURRENT_ROUND="${AUTOFIX_ITERATION}"
else
	CURRENT_ROUND="1"
fi

ARTIFACT_DIR=".ai/review_runtime/pr-${PR_NUMBER}/round-${CURRENT_ROUND}"
ARTIFACT_PATH="${ARTIFACT_DIR}/judge_interim.json"
mkdir -p "${ARTIFACT_DIR}"
rm -f "${ARTIFACT_PATH}"

if [ -z "${CURRENT_HEAD_SHA}" ]; then
	judge_interim_log_fail "missing_head_sha" "${CURRENT_ROUND}" "${ARTIFACT_PATH}"
	exit 0
fi

if [ ! -f "${PROMPT_TEMPLATE}" ]; then
	judge_interim_log_fail "missing_prompt" "${CURRENT_ROUND}" "${ARTIFACT_PATH}"
	exit 0
fi

JUDGE_INTERIM_REASONING="${JUDGE_INTERIM_REASONING:-low}"
case "${JUDGE_INTERIM_REASONING}" in
	xhigh|high|medium|low|none) ;;
	*)
		JUDGE_INTERIM_REASONING="low"
		;;
esac

JUDGE_INTERIM_TIMEOUT_S="${JUDGE_INTERIM_TIMEOUT_S:-120}"
if ! [[ "${JUDGE_INTERIM_TIMEOUT_S}" =~ ^[0-9]+$ ]] || [ "${JUDGE_INTERIM_TIMEOUT_S}" -lt 1 ]; then
	JUDGE_INTERIM_TIMEOUT_S="120"
fi

PROMPT_FILE="${RUNTIME_DIR}/judge_interim_prompt.txt"
RAW_OUTPUT_FILE="${RUNTIME_DIR}/judge_interim_raw.txt"
STDERR_FILE="${RUNTIME_DIR}/judge_interim_stderr.txt"
ISSUE_CONTEXT_FILE="${RUNTIME_DIR}/judge_interim_issue_context.txt"

if [ -s "${LINKED_ISSUE_CONTEXT_FILE:-}" ]; then
	cp "${LINKED_ISSUE_CONTEXT_FILE}" "${ISSUE_CONTEXT_FILE}"
elif [ -s "${PR_META_FILE:-}" ]; then
	cp "${PR_META_FILE}" "${ISSUE_CONTEXT_FILE}"
else
	printf '%s\n' 'No linked issue or PR metadata context available.' > "${ISSUE_CONTEXT_FILE}"
fi

LATEST_COMMIT_DIFF="$(git show --find-renames --stat --patch --format=medium "${CURRENT_HEAD_SHA}" 2>/dev/null || printf '%s\n' '(latest commit diff unavailable)')"

{
	if [ -f ./pre_assembled_static.txt ]; then
		cat ./pre_assembled_static.txt
		echo
	fi
	if [ -n "${RUNTIME_DIR:-}" ] && [ -s "${RUNTIME_DIR}/static_readme_trimmed.txt" ]; then
		echo "=== BEGIN UNTRUSTED PR README.MD (trimmed) ==="
		while IFS= read -r review_readme_line || [ -n "${review_readme_line}" ]; do
			printf 'UNTRUSTED_DATA: %s\n' "${review_readme_line}"
		done < "${RUNTIME_DIR}/static_readme_trimmed.txt"
		echo "=== END UNTRUSTED PR README.MD (trimmed) ==="
		echo
	fi
	echo "=== JUDGE INTERIM TASK ==="
	echo
	if [ -x "${SUPPORT_SCRIPTS_DIR}/render_prompt.sh" ]; then
		(
			cd "${SUPPORT_ROOT_DIR}"
			bash "${SUPPORT_SCRIPTS_DIR}/render_prompt.sh" "${PROMPT_TEMPLATE}"
		)
	else
		cat "${PROMPT_TEMPLATE}"
	fi
	echo
	echo "TOOL_CALL_BUDGET: ${TOOL_CALL_BUDGET_JUDGE:-50}"
	echo
	echo "=== ROUND CONTEXT ==="
	echo "round: ${CURRENT_ROUND}"
	echo "head_sha: ${CURRENT_HEAD_SHA}"
	echo
	echo "=== REQUIREMENT CONTEXT ==="
	cat "${ISSUE_CONTEXT_FILE}"
	echo
	echo "=== LATEST LOCAL COMMIT DIFF ==="
	printf '%s\n' "${LATEST_COMMIT_DIFF}"
} > "${PROMPT_FILE}"

# The prompt carries PR-derived text, so the model runs only in the
# credential-free, network-isolated review sandbox (read-only role
# JUDGE_INTERIM), never as a host OpenCode process that could read the
# credential-bearing checkout (sibling of findings
# review-summarizer-host-fallback / review-smoke-host-opencode).  An
# unavailable sandbox refuses the call; the interim judge stays fail-open.
judge_interim_sandbox_sh="${SUPPORT_SCRIPTS_DIR}/review_untrusted_sandbox.sh"
judge_interim_sandbox_root=""
judge_interim_sandbox_cleanup()
{
	[ -n "${judge_interim_sandbox_root:-}" ] || return 0
	if ! REVIEW_SANDBOX_ROOT="${judge_interim_sandbox_root}" timeout --signal=TERM --kill-after=10s -- 30s \
		bash "${judge_interim_sandbox_sh}" cleanup >/dev/null 2>&1; then
		echo "::warning::judge_interim: review sandbox cleanup failed." >&2
	fi
	judge_interim_sandbox_root=""
}
trap judge_interim_sandbox_cleanup EXIT
judge_interim_isolation_refuse()
{
	# $2 names the engine (default codex, so the codex log line is unchanged).
	echo "::error::REVIEW_UTILITY_ISOLATION role=JUDGE_INTERIM engine=${2:-codex} outcome=refused reason=$1" >&2
	judge_interim_log_fail "isolation_unavailable" "${CURRENT_ROUND}" "${ARTIFACT_PATH}"
	exit 0
}

OPENCODE_HELPERS_PATH="${OPENCODE_HELPERS_PATH:-${SUPPORT_SCRIPTS_DIR}/opencode_helpers.sh}"
OPENCODE_CONFIG_WRITER_PATH="${OPENCODE_CONFIG_WRITER_PATH:-${SUPPORT_SCRIPTS_DIR}/write_opencode_config.sh}"
if [ ! -f "${OPENCODE_HELPERS_PATH}" ] || ! source "${OPENCODE_HELPERS_PATH}" 2>/dev/null; then
	judge_interim_log_fail "missing_opencode_helpers" "${CURRENT_ROUND}" "${ARTIFACT_PATH}"
	exit 0
fi

# Claude engine branch (Phase 4, Refs #10483). Only the exact value `claude`
# of AI_ENGINE_RESOLVED_JUDGE_INTERIM (written by the "Resolve AI engine"
# step) selects it; empty or any other value keeps the OpenCode path below.
# The Claude run uses the read-only JUDGE_INTERIM role of the review sandbox
# on Sonnet at JUDGE_INTERIM_REASONING, bounded by JUDGE_INTERIM_TIMEOUT_S.
# Exit 75 (pool unavailable) falls through to OpenCode in a fresh codex
# sandbox; exit 76 is a policy refusal (claude_refused); any other failure is
# claude_failed. The interim judge stays advisory and fail-open throughout.
judge_interim_use_claude=false
if [ "${AI_ENGINE_RESOLVED_JUDGE_INTERIM:-}" = "claude" ]; then
	judge_interim_use_claude=true
	# Without a pool account in the role's tier the sandboxed Claude run can
	# only refuse (exit 76) or fall back (exit 75) before any model call, so
	# decide that here and skip the Claude image build.
	judge_interim_engine_sh="${SUPPORT_SCRIPTS_DIR}/ai_engine.sh"
	judge_interim_claude_accounts=""
	# The role's capacity tier, as the sandbox resolves it
	# (ai_engine_role_tier), so a per-role tier override reads the same pool.
	judge_interim_claude_tier="utility"
	if [ -f "${judge_interim_engine_sh}" ] && [ ! -L "${judge_interim_engine_sh}" ]; then
		judge_interim_claude_tier="$(bash -c 'source "$0" >/dev/null 2>&1 || exit 2; ai_engine_role_tier JUDGE_INTERIM' "${judge_interim_engine_sh}" 2>/dev/null || true)"
		case "${judge_interim_claude_tier}" in core|standard|utility) ;; *) judge_interim_claude_tier="utility" ;; esac
		judge_interim_claude_accounts="$(bash -c 'source "$0" >/dev/null 2>&1 || exit 2; ai_engine_accounts "$1"' "${judge_interim_engine_sh}" "${judge_interim_claude_tier}" 2>/dev/null || true)"
	fi
	if [ -z "${judge_interim_claude_accounts}" ]; then
		# Apply the same fallback policy (and fallback record) as the
		# sandbox's own no-account path, without a capacity wait (plan D2):
		# exit 75 (capacity, or AI_ENGINE_FALLBACK_POLICY=always) starts
		# with OpenCode; a refused non-capacity reason such as no_credential
		# (exit 76) is claude_refused, as a sandboxed run would be.
		judge_interim_no_account_rc=76
		if [ -f "${judge_interim_engine_sh}" ] && [ ! -L "${judge_interim_engine_sh}" ]; then
			if CLAUDE_POOL_CAPACITY_WAIT_ENABLED=false bash -c 'source "$0" >/dev/null 2>&1 || exit 2; ai_engine_tier_fallback JUDGE_INTERIM "$1" "$(ai_engine_no_account_reason "$1")"; exit "${AI_ENGINE_FALLBACK_EXIT:-76}"' \
				"${judge_interim_engine_sh}" "${judge_interim_claude_tier}" >/dev/null; then
				judge_interim_no_account_rc=0
			else
				judge_interim_no_account_rc=$?
			fi
		fi
		# Exit 2 above means a regular ai_engine.sh failed to source; report it
		# like a missing or symlinked helper (ai_engine_tier_fallback only
		# exits 75/76/80), so both unusable-helper cases leave a record.
		if [ ! -f "${judge_interim_engine_sh}" ] || [ -L "${judge_interim_engine_sh}" ] || [ "${judge_interim_no_account_rc}" -eq 2 ]; then
			# Unsourced helper: mirror sandbox_refuse_unsourced (record, policy
			# `always` starts OpenCode, otherwise the REFUSED follower line).
			echo "AI_ENGINE_FALLBACK role=JUDGE_INTERIM reason=support_missing" >&2
			judge_interim_unsourced_policy=capacity; judge_interim_unsourced_action=refused
			if [ "${AI_ENGINE_FALLBACK_POLICY:-capacity}" = always ]; then judge_interim_unsourced_policy=always; judge_interim_unsourced_action=codex; judge_interim_no_account_rc=75; fi
			judge_interim_unsourced_records="${AI_ENGINE_FALLBACK_RECORDS_FILE:-${RUNNER_TEMP:-/tmp}/ai-engine-fallback-records.tsv}"
			[ -L "${judge_interim_unsourced_records}" ] || printf 'v1\t%s\tJUDGE_INTERIM\tsupport_missing\tnon_capacity\t%s\t%s\n' "$(date -u +%s)" "${judge_interim_unsourced_action}" "${judge_interim_unsourced_policy}" >> "${judge_interim_unsourced_records}" 2>/dev/null || true
			[ "${judge_interim_no_account_rc}" -eq 75 ] || echo "::error::AI_ENGINE_FALLBACK_REFUSED role=JUDGE_INTERIM reason=support_missing" >&2
		fi
		if [ "${judge_interim_no_account_rc}" -ne 75 ]; then
			judge_interim_log_fail "claude_refused" "${CURRENT_ROUND}" "${ARTIFACT_PATH}"
			exit 0
		fi
		judge_interim_use_claude=false
	fi
fi
if [ "${judge_interim_use_claude}" = "true" ]; then
	JUDGE_INTERIM_CLAUDE_STDERR_FILE="${RUNTIME_DIR}/judge_interim_claude_stderr.txt"
	: > "${RAW_OUTPUT_FILE}"
	: > "${JUDGE_INTERIM_CLAUDE_STDERR_FILE}"
	if [ ! -f "${judge_interim_sandbox_sh}" ] || [ -L "${judge_interim_sandbox_sh}" ]; then
		judge_interim_isolation_refuse sandbox_unavailable claude
	fi
	if ! judge_interim_sandbox_root="$(timeout --signal=TERM --kill-after=10s -- 600s \
		bash "${judge_interim_sandbox_sh}" prepare-ephemeral claude 2>>"${JUDGE_INTERIM_CLAUDE_STDERR_FILE}")" \
		|| [ -z "${judge_interim_sandbox_root}" ]; then
		judge_interim_sandbox_root=""
		grep -E '^(::[a-z]+::)?(AI_ENGINE_|CLAUDE_POOL|REVIEW_SANDBOX)' "${JUDGE_INTERIM_CLAUDE_STDERR_FILE}" >&2 || true
		rm -f "${JUDGE_INTERIM_CLAUDE_STDERR_FILE}"
		judge_interim_isolation_refuse sandbox_unavailable claude
	fi
	# A capacity wait (exit 80) would stall the review job; the advisory
	# interim judge opts out of it (plan decision D2).
	if CLAUDE_POOL_CAPACITY_WAIT_ENABLED=false REVIEW_SANDBOX_ROOT="${judge_interim_sandbox_root}" \
		timeout --signal=TERM --kill-after=30s -- "${JUDGE_INTERIM_TIMEOUT_S}" \
		bash "${judge_interim_sandbox_sh}" run "${PROMPT_FILE}" "${RAW_OUTPUT_FILE}" \
		claude-sonnet-5-5 "${JUDGE_INTERIM_REASONING}" /dev/null \
		claude JUDGE_INTERIM read \
		< "${PROMPT_FILE}" >/dev/null 2>> "${JUDGE_INTERIM_CLAUDE_STDERR_FILE}"; then
		judge_interim_claude_rc=0
	else
		judge_interim_claude_rc=$?
	fi
	judge_interim_sandbox_cleanup
	# The full stderr can carry PR-derived text; only fixed-prefix engine,
	# pool and sandbox lines reach the job log.
	grep -E '^(::[a-z]+::)?(AI_ENGINE_|CLAUDE_POOL|REVIEW_SANDBOX)' "${JUDGE_INTERIM_CLAUDE_STDERR_FILE}" >&2 || true
	# The raw stderr is no longer needed once its safe lines are logged.
	rm -f "${JUDGE_INTERIM_CLAUDE_STDERR_FILE}"
	case "${judge_interim_claude_rc}" in
		0)
			judge_interim_claude_clean="${RAW_OUTPUT_FILE}.ansi-clean"
			if opencode_strip_ansi < "${RAW_OUTPUT_FILE}" > "${judge_interim_claude_clean}"; then
				mv "${judge_interim_claude_clean}" "${RAW_OUTPUT_FILE}"
			else
				rm -f "${judge_interim_claude_clean}"
			fi
			judge_interim_claude_remaining=""
			if judge_interim_claude_remaining="$(extract_and_validate_judge_interim_json "${RAW_OUTPUT_FILE}" "${ARTIFACT_PATH}" "${CURRENT_ROUND}" "${CURRENT_HEAD_SHA}" 2>/dev/null)" \
				&& [ -s "${ARTIFACT_PATH}" ]; then
				judge_interim_log_ok "${CURRENT_ROUND}" "${CURRENT_HEAD_SHA}" "${judge_interim_claude_remaining}" "${ARTIFACT_PATH}"
				exit 0
			fi
			rm -f "${ARTIFACT_PATH}"
			judge_interim_log_fail "claude_failed" "${CURRENT_ROUND}" "${ARTIFACT_PATH}"
			exit 0
			;;
		2)
			judge_interim_isolation_refuse sandbox_helper_outdated claude
			;;
		75)
			# Pool unavailable: run the unchanged OpenCode path below in a
			# fresh codex sandbox; never validate stale Claude output.
			: > "${RAW_OUTPUT_FILE}"
			;;
		76)
			judge_interim_log_fail "claude_refused" "${CURRENT_ROUND}" "${ARTIFACT_PATH}"
			exit 0
			;;
		*)
			judge_interim_log_fail "claude_failed" "${CURRENT_ROUND}" "${ARTIFACT_PATH}"
			exit 0
			;;
	esac
fi
if [ ! -f "${OPENCODE_CONFIG_WRITER_PATH}" ] || [ ! -r "${OPENCODE_CONFIG_WRITER_PATH}" ]; then
	opencode_emit_failure_alert review_run_judge_interim reviewer "${MODEL_EDITOR:-openai/gpt-6-sol}" 1 config_writer_missing || true
	judge_interim_log_fail "config_writer_missing" "${CURRENT_ROUND}" "${ARTIFACT_PATH}"
	exit 0
fi

JUDGE_INTERIM_OPENCODE_CONFIG="${RUNTIME_DIR}/judge_interim_opencode.json"
JUDGE_INTERIM_OPENCODE_WORKSPACE="$(pwd)"
if ! bash "${OPENCODE_CONFIG_WRITER_PATH}" \
	--role reviewer \
	--model "${MODEL_EDITOR:-openai/gpt-6-sol}" \
	--project-path "${JUDGE_INTERIM_OPENCODE_WORKSPACE}" \
	--config-path "${JUDGE_INTERIM_OPENCODE_CONFIG}" \
	--serena off; then
	opencode_emit_failure_alert review_run_judge_interim reviewer "${MODEL_EDITOR:-openai/gpt-6-sol}" 1 config_generation || true
	judge_interim_log_fail "config_generation" "${CURRENT_ROUND}" "${ARTIFACT_PATH}"
	exit 0
fi
if ! opencode_require_bootstrap review_run_judge_interim reviewer "${MODEL_EDITOR:-openai/gpt-6-sol}" \
	"${JUDGE_INTERIM_OPENCODE_CONFIG}" "${OPENCODE_VERSION:-1.18.23}" "${OPENCODE_CONFIG_WRITER_PATH}"; then
	judge_interim_log_fail "opencode_bootstrap" "${CURRENT_ROUND}" "${ARTIFACT_PATH}"
	exit 0
fi

: > "${RAW_OUTPUT_FILE}"
: > "${STDERR_FILE}"
if [ ! -f "${judge_interim_sandbox_sh}" ] || [ -L "${judge_interim_sandbox_sh}" ]; then
	judge_interim_isolation_refuse sandbox_unavailable
fi
if ! judge_interim_sandbox_root="$(timeout --signal=TERM --kill-after=10s -- 600s \
	bash "${judge_interim_sandbox_sh}" prepare-ephemeral codex 2>>"${STDERR_FILE}")" \
	|| [ -z "${judge_interim_sandbox_root}" ]; then
	judge_interim_sandbox_root=""
	judge_interim_isolation_refuse sandbox_unavailable
fi

if REVIEW_SANDBOX_ROOT="${judge_interim_sandbox_root}" timeout --signal=TERM --kill-after=30s -- "${JUDGE_INTERIM_TIMEOUT_S}" \
	bash "${judge_interim_sandbox_sh}" run "${PROMPT_FILE}" "${RAW_OUTPUT_FILE}" \
	"${MODEL_EDITOR:-openai/gpt-6-sol}" "${JUDGE_INTERIM_REASONING}" "${JUDGE_INTERIM_OPENCODE_CONFIG}" \
	codex JUDGE_INTERIM read \
	< "${PROMPT_FILE}" >/dev/null 2>> "${STDERR_FILE}"; then
	cmd_rc=0
else
	cmd_rc=$?
fi
judge_interim_sandbox_cleanup
if [ "${cmd_rc}" -eq 2 ]; then
	judge_interim_isolation_refuse sandbox_helper_outdated
fi

judge_interim_clean_output="${RAW_OUTPUT_FILE}.ansi-clean"
if opencode_strip_ansi < "${RAW_OUTPUT_FILE}" > "${judge_interim_clean_output}"; then
	mv "${judge_interim_clean_output}" "${RAW_OUTPUT_FILE}"
else
	rm -f "${judge_interim_clean_output}"
fi
judge_interim_clean_stderr="${STDERR_FILE}.ansi-clean"
if opencode_strip_ansi < "${STDERR_FILE}" > "${judge_interim_clean_stderr}"; then
	mv "${judge_interim_clean_stderr}" "${STDERR_FILE}"
else
	rm -f "${judge_interim_clean_stderr}"
fi
if [ "${cmd_rc}" -ne 0 ]; then
	opencode_emit_failure_alert review_run_judge_interim reviewer "${MODEL_EDITOR:-openai/gpt-6-sol}" "${cmd_rc}" invocation_failed || true
fi

remaining_count=""
if remaining_count="$(extract_and_validate_judge_interim_json "${RAW_OUTPUT_FILE}" "${ARTIFACT_PATH}" "${CURRENT_ROUND}" "${CURRENT_HEAD_SHA}" 2>/dev/null)" \
	&& [ -s "${ARTIFACT_PATH}" ]; then
	judge_interim_log_ok "${CURRENT_ROUND}" "${CURRENT_HEAD_SHA}" "${remaining_count}" "${ARTIFACT_PATH}"
	exit 0
fi

if remaining_count="$(extract_and_validate_judge_interim_json "${STDERR_FILE}" "${ARTIFACT_PATH}" "${CURRENT_ROUND}" "${CURRENT_HEAD_SHA}" 2>/dev/null)" \
	&& [ -s "${ARTIFACT_PATH}" ]; then
	judge_interim_log_ok "${CURRENT_ROUND}" "${CURRENT_HEAD_SHA}" "${remaining_count}" "${ARTIFACT_PATH}"
	exit 0
fi

rm -f "${ARTIFACT_PATH}"
failure_reason="json_parse_failed"
if [ "${cmd_rc}" -eq 124 ]; then
	failure_reason="timeout"
elif [ "${cmd_rc}" -eq 137 ]; then
	failure_reason="killed"
elif [ "${cmd_rc}" -ne 0 ]; then
	failure_reason="llm_failed"
fi

judge_interim_log_fail "${failure_reason}" "${CURRENT_ROUND}" "${ARTIFACT_PATH}"
exit 0
