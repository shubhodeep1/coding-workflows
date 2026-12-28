#!/usr/bin/env bash
# Consolidate N reviewer outputs from one review pass into a single findings
# ledger via OpenCode (model: openai/gpt-6-luna, reasoning: medium).
#
# Invoked twice per review run:
#   --prefix pass1  --output ${CROSS_POLLINATION_FILE}  → feeds pass-2 reviewers
#   --prefix review --output ${REVIEWER_CONSENSUS_FILE} → feeds editor + memory
#
# Reads every ${PREVIOUS_REVIEWS_DIR}/<prefix>_<safe_model>.txt, builds one
# prompt with per-reviewer sentinels, and spawns OpenCode with an isolated
# reviewer-role config so the model/reasoning selection cannot leak into the
# editor call. Retries up to 10× with exponential backoff (5s, 10s, 20s, 40s, 80s,
# 160s, 320s, 640s, 1280s between attempts; no cap) on empty stdout /
# non-zero exit / timeout. Hard-fails the workflow on final failure — the
# job-level "Telegram failure" step in review_autofix.yml surfaces the
# incident to the operator. The PR-closed sentinel is polled every 2s during
# each backoff sleep so a mid-retry PR close exits cleanly without waiting
# out the remaining delay.
#
# Env contract:
#   PREVIOUS_REVIEWS_DIR              dir holding <prefix>_*.txt
#   RUNTIME_DIR                       dir for temp OpenCode config + logs
#   SUPPORT_SCRIPTS_DIR               helper scripts (for gh_helpers.sh)
#   XPOLL_SUMMARISER_MODEL            default: openai/gpt-6-luna
#   XPOLL_SUMMARISER_REASONING        default: medium
#   XPOLL_SUMMARISER_LINES_PER_REVIEWER  target lines per reviewer section (default 160)
#   XPOLL_SUMMARISER_CALL_TIMEOUT_SECS   per-attempt timeout (default 2400)
#   XPOLL_SUMMARISER_MAX_INPUT_LINES     pre-truncate per-reviewer input above this (default 3000)
#   PR_NUMBER                         used to honour /tmp/pr_closed_sentinel_<n>

set -euo pipefail

PREFIX=""
OUTPUT=""
while [ $# -gt 0 ]; do
	case "$1" in
		--prefix)
			PREFIX="$2"; shift 2 ;;
		--output)
			OUTPUT="$2"; shift 2 ;;
		*)
			echo "summarize_reviewer_consensus.sh: unknown arg '$1'" >&2
			exit 2 ;;
	esac
done

case "${PREFIX}" in
	pass1|review) ;;
	*)
		echo "summarize_reviewer_consensus.sh: --prefix must be 'pass1' or 'review' (got '${PREFIX}')" >&2
		exit 2 ;;
esac
if [ -z "${OUTPUT}" ]; then
	echo "summarize_reviewer_consensus.sh: --output is required" >&2
	exit 2
fi

: "${PREVIOUS_REVIEWS_DIR:?PREVIOUS_REVIEWS_DIR must be set}"
: "${RUNTIME_DIR:?RUNTIME_DIR must be set}"

# Resolve support helpers from this script's own directory unless the
# workflow passed an absolute SUPPORT_SCRIPTS_DIR: a relative default resolves
# against the PR checkout, whose copies of the sandbox and engine helpers are
# untrusted (finding review-summarizer-host-fallback).
_self_dir="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
if [[ "${SUPPORT_SCRIPTS_DIR:-}" != /* ]]; then
	echo "::warning::summarize_reviewer_consensus: SUPPORT_SCRIPTS_DIR is unset or not absolute; using this script's own directory." >&2
	SUPPORT_SCRIPTS_DIR="${_self_dir}"
fi

# Source gh_helpers.sh for sanitize_codex_prompt_file (best-effort).
if [ -f "${SUPPORT_SCRIPTS_DIR}/gh_helpers.sh" ]; then
	# shellcheck source=gh_helpers.sh
	# shellcheck disable=SC1091
	source "${SUPPORT_SCRIPTS_DIR}/gh_helpers.sh" 2>/dev/null || true
fi

SUMMARISER_MODEL="${XPOLL_SUMMARISER_MODEL:-openai/gpt-6-luna}"
summariser_helpers_alert_model="$(printf '%s' "${SUMMARISER_MODEL}" | LC_ALL=C tr -c 'A-Za-z0-9_.:/+-' '_')"
if [ -z "${summariser_helpers_alert_model}" ]; then
	summariser_helpers_alert_model="unknown"
fi
OPENCODE_HELPERS_PATH="${OPENCODE_HELPERS_PATH:-${SUPPORT_SCRIPTS_DIR}/opencode_helpers.sh}"
OPENCODE_CONFIG_WRITER_PATH="${OPENCODE_CONFIG_WRITER_PATH:-${SUPPORT_SCRIPTS_DIR}/write_opencode_config.sh}"
# shellcheck source=/dev/null
if [ ! -f "${OPENCODE_HELPERS_PATH}" ] || ! source "${OPENCODE_HELPERS_PATH}" 2>/dev/null; then
	summariser_helpers_missing_alert="opencode_agent_failure phase=review_summariser role=reviewer model=${summariser_helpers_alert_model} rc=1 failure_class=helpers_missing"
	if ! type tg_send_msg >/dev/null 2>&1 && [ -r "${SUPPORT_SCRIPTS_DIR}/tg_helpers.sh" ]; then
		# shellcheck source=/dev/null
		source "${SUPPORT_SCRIPTS_DIR}/tg_helpers.sh" 2>/dev/null || true
	fi
	if type tg_send_msg >/dev/null 2>&1; then
		tg_send_msg "${summariser_helpers_missing_alert}" ERROR >/dev/null || true
	fi
	echo "${summariser_helpers_missing_alert}" >&2
	exit 1
fi
if [ ! -f "${OPENCODE_CONFIG_WRITER_PATH}" ] || [ ! -r "${OPENCODE_CONFIG_WRITER_PATH}" ]; then
	opencode_emit_failure_alert review_summariser reviewer "${SUMMARISER_MODEL}" 1 config_writer_missing || true
	exit 1
fi

SUMMARISER_REASONING="${XPOLL_SUMMARISER_REASONING:-medium}"
SUMMARISER_TARGET_PER_REVIEWER="${XPOLL_SUMMARISER_LINES_PER_REVIEWER:-160}"
SUMMARISER_CALL_TIMEOUT="${XPOLL_SUMMARISER_CALL_TIMEOUT_SECS:-2400}"
SUMMARISER_MAX_INPUT_LINES="${XPOLL_SUMMARISER_MAX_INPUT_LINES:-3000}"

if [ -n "${PR_NUMBER:-}" ] && [ -f "/tmp/pr_closed_sentinel_${PR_NUMBER}" ]; then
	echo "summariser (${PREFIX}): PR #${PR_NUMBER} closed — skipping summarisation." >&2
	mkdir -p "$(dirname "${OUTPUT}")"
	printf '(No consensus — PR closed during review.)\n' > "${OUTPUT}"
	exit 0
fi

# ── Gather inputs ────────────────────────────────────────────────────────
shopt -s nullglob
input_files=( "${PREVIOUS_REVIEWS_DIR}/${PREFIX}_"*.txt )
shopt -u nullglob

declare -a reviewer_files=()
declare -a reviewer_slugs=()
for f in "${input_files[@]}"; do
	[ -f "${f}" ] || continue
	# Exclude status/log files that share the prefix.
	case "$(basename "${f}")" in
		status_*|*.log) continue ;;
	esac
	# Drop files containing only a failure marker — nothing to summarise.
	if grep -q '^.*failed after retries' "${f}" 2>/dev/null; then
		continue
	fi
	# Drop slots whose reviewer did not finish with `success` (failed,
	# skipped_budget, skipped_unmapped, skipped_open, pr_closed, ...): the
	# per-slot output is then an infrastructure failure notice, not a review,
	# and must not reach the ledger as a finding. review_run_reviewers.sh writes
	# status_<prefix>_<safe_model>.txt next to <prefix>_<safe_model>.txt. An
	# input with no status file (older layout) is kept, as before.
	summariser_status_file="${PREVIOUS_REVIEWS_DIR}/status_$(basename "${f}")"
	if [ -f "${summariser_status_file}" ]; then
		summariser_status_value="$(tr -d '[:space:]' < "${summariser_status_file}" 2>/dev/null || true)"
		if [ "${summariser_status_value}" != "success" ]; then
			echo "summariser (${PREFIX}): skipping $(basename "${f}") — reviewer status is '${summariser_status_value:-<empty>}', not 'success'." >&2
			continue
		fi
	fi
	if [ ! -s "${f}" ]; then
		continue
	fi
	local_slug="$(basename "${f}" .txt)"
	local_slug="${local_slug#${PREFIX}_}"
	reviewer_files+=( "${f}" )
	reviewer_slugs+=( "${local_slug}" )
done

if [ "${#reviewer_files[@]}" -eq 0 ]; then
	echo "summariser (${PREFIX}): no non-empty ${PREFIX}_*.txt inputs — writing empty ledger." >&2
	mkdir -p "$(dirname "${OUTPUT}")"
	{
		echo "=== CONSENSUS FINDINGS ==="
		echo "(No findings reported.)"
		echo "=== END CONSENSUS FINDINGS ==="
		echo
		echo "=== CONSENSUS TASK GAPS ==="
		echo "(No task gaps reported.)"
		echo "=== END CONSENSUS TASK GAPS ==="
	} > "${OUTPUT}"
	exit 0
fi

# ── Build prompt ─────────────────────────────────────────────────────────
n_reviewers="${#reviewer_files[@]}"
target_lines=$(( SUMMARISER_TARGET_PER_REVIEWER * n_reviewers + 120 ))

prompt_file="$(mktemp "${RUNTIME_DIR}/summariser_prompt_${PREFIX}.XXXXXX")"
{
	cat <<PROMPT_HEADER
You compress ${n_reviewers} ${PREFIX} code-review outputs into ONE consolidated
findings ledger plus per-reviewer sections. This is STRICT summarisation plus
cross-reviewer deduplication. Do NOT invent, weaken, strengthen, or drop
findings.

Every reviewer output you need is inlined below between the BEGIN/END INPUTS
markers; that text is your only input. Do NOT call any tool: do not read, list,
glob, or grep files, and do not try to open reviewer outputs on disk (file
access outside the checkout is rejected, and a run that ends on a rejected
tool call produces no ledger). If an input block is short, truncated, a bare
failure notice, or narration without findings, summarise exactly what it
says; for a block with no findings use "(No findings reported.)". Reply with
the ledger text only. Do NOT paraphrase source lines that cite file paths or
line numbers — copy them verbatim.

OUTPUT FORMAT (sentinel-delimited, in this exact order, nothing before or after):

=== CONSENSUS FINDINGS ===
- {file}:{line_range} | severity={low|medium|high|critical} | confidence=[1-5]
  flagged_by: [<reviewer_slug>, <reviewer_slug>, ...]
  PROBLEM: one-sentence statement of the bug
  WHY: one-sentence justification; on severity disagreement use the HIGHEST
       and note the disagreement
- ...
=== END CONSENSUS FINDINGS ===

=== CONSENSUS TASK GAPS ===
- requirement: <verbatim quote or close paraphrase from the LINKED ISSUE / PR DESCRIPTION>
  expected_change_site: <file or symbol where the missing implementation belongs>
  confidence=[1-5]
  flagged_by: [<reviewer_slug>, <reviewer_slug>, ...]
  EVIDENCE: which file(s) / symbol(s) / hunk(s) should contain the implementation but do not
- ...
=== END CONSENSUS TASK GAPS ===

=== FINDINGS FROM <reviewer_slug_1> ===
- {file}:{line_range} | severity=... | confidence=...
  PROBLEM: ...
  WHY: ...
=== END FINDINGS FROM <reviewer_slug_1> ===

(one per-reviewer section per input block, in input order)

How to bucket reviewer entries:
- Entries that follow the standard reviewer issue shape (File:/Line or code reference:/Problem:/Why it fails at runtime:/ISSUE_CONFIDENCE:) belong in CONSENSUS FINDINGS.
- Entries emitted under a reviewer's "TASK COMPLETENESS / INTENT GAPS" checklist heading, or that follow the TASK_GAP shape (Requirement:/Expected change site:/Evidence of absence:/ISSUE_CONFIDENCE:), belong in CONSENSUS TASK GAPS. Do NOT shoehorn a TASK_GAP into CONSENSUS FINDINGS just because it lacks a file:line.
- Always emit BOTH blocks even when one is empty; the empty body is the single line "(No findings reported.)" or "(No task gaps reported.)".

Deduplication rules for the CONSENSUS FINDINGS block:
1. Two findings are duplicates when they refer to the same file AND their line
   ranges overlap OR abut within 5 lines AND they describe the same root cause
   (same class of bug — e.g. both "null-deref on req.user", not merely "bug on
   line 42"). When in doubt, do NOT merge; emit separately.
2. When merging, union flagged_by. Keep file + tightest line range spanning
   all reviewer claims. severity = max across reviewers. confidence = max
   across reviewers. PROBLEM = clearest phrasing.
3. Findings from ONE reviewer still appear in CONSENSUS with flagged_by: [that_slug].
   Do not suppress singletons.

Deduplication rules for the CONSENSUS TASK GAPS block:
A. Two task gaps are duplicates when they describe the same missing deliverable
    (same requirement intent — e.g. both "phone-format validator missing", not merely
    "something missing in user_importer.py") AND they name the same expected change
    site (same file OR same symbol). When in doubt, do NOT merge; emit separately.
B. When merging task gaps, union flagged_by. confidence = max across reviewers.
    Keep the clearest requirement phrasing and the most specific expected_change_site.
    Union the EVIDENCE lines into one comma-separated statement.
C. Singleton task gaps still appear in CONSENSUS TASK GAPS with flagged_by: [that_slug].
    Do not suppress them just because only one reviewer surfaced the gap.

Per-reviewer sections:
4. Preserve EVERY distinct finding from each input block, including TASK_GAP entries
   in their original TASK_GAP shape. If space is tight, prefer high-severity /
   high-confidence first; NEVER drop silently — collapse related items into a
   single bullet suffixed "(N related items)".
5. Keep file paths and line numbers verbatim. Do not guess.
6. Do not invent severity or confidence. Omit the field if the source did not
   state one.
7. If a source block reported no findings, its body is:
   (No findings reported.)

Global constraints:
8. No prose. No preambles. No markdown headers other than the === sentinels.
9. Target total length <= ${target_lines} lines. Count before replying; compress
   per-reviewer sections further (never the CONSENSUS or CONSENSUS TASK GAPS blocks) if over.
10. Emit nothing after the final === END FINDINGS FROM <last_slug> === line.

--- BEGIN INPUTS ---
PROMPT_HEADER

	for i in "${!reviewer_files[@]}"; do
		f="${reviewer_files[$i]}"
		slug="${reviewer_slugs[$i]}"
		echo
		echo "--- BEGIN ${PREFIX^^} OUTPUT FROM ${slug} ---"
		# Per-reviewer pre-truncation keeps the whole prompt within the model
		# context budget even if one reviewer produced an enormous log.
		head -n "${SUMMARISER_MAX_INPUT_LINES}" "${f}"
		echo "--- END ${PREFIX^^} OUTPUT FROM ${slug} ---"
	done
	echo
	echo "--- END INPUTS ---"
} > "${prompt_file}"

echo "summariser (${PREFIX}): ${n_reviewers} input(s); target_lines=${target_lines}; prompt_bytes=$(wc -c < "${prompt_file}")"

# ── Isolated reviewer-role OpenCode config ─────────────────────────────
summariser_opencode_root="${RUNNER_TEMP:-${HOME}/.cache}/opencode_summariser"
mkdir -p "${summariser_opencode_root}"
summariser_opencode_dir="$(mktemp -d "${summariser_opencode_root}/${PREFIX}.XXXXXX")" || {
	echo "summariser (${PREFIX}): FATAL — failed to create temp OpenCode config directory." >&2
	exit 1
}
summariser_opencode_config="${summariser_opencode_dir}/opencode.json"
summariser_workspace="${GITHUB_WORKSPACE:-$(pwd)}"
summariser_sandbox_root=""
trap '{ ! declare -F summariser_sandbox_cleanup >/dev/null || summariser_sandbox_cleanup; }; rm -rf "${summariser_opencode_dir}" "${prompt_file}" 2>/dev/null || true' EXIT

if ! bash "${OPENCODE_CONFIG_WRITER_PATH}" \
	--role reviewer \
	--model "${SUMMARISER_MODEL}" \
	--project-path "${summariser_workspace}" \
	--config-path "${summariser_opencode_config}" \
	--serena off; then
	opencode_emit_failure_alert review_summariser reviewer "${SUMMARISER_MODEL}" 1 config_generation || true
	exit 1
fi
if ! opencode_require_bootstrap review_summariser reviewer "${SUMMARISER_MODEL}" \
	"${summariser_opencode_config}" "${OPENCODE_VERSION:-1.18.23}" "${OPENCODE_CONFIG_WRITER_PATH}"; then
	exit 1
fi

# ── Engine selection (role SUMMARISER, plan item 3d) ─────────────────────
# The summariser reads PR-derived reviewer output, so every engine runs only
# in the network-isolated review sandbox (review_untrusted_sandbox.sh,
# read-only, credential-free relay), like the consolidator; host claude_run
# refuses review roles. Order: Claude in a fresh sandbox; on exit 75 (Claude
# unavailable) or 2 (outdated helper) OpenCode in a fresh sandbox. A codex
# selection (AI_ENGINE_SUMMARISER=codex, AI_ENGINE=codex, the ai:codex label,
# no pool credential, missing ai_engine.sh) starts with sandboxed OpenCode.
# Host OpenCode is never used (finding review-summarizer-host-fallback): when
# the sandbox cannot be prepared the attempt is refused with rc 77 and a
# REVIEW_UTILITY_ISOLATION line, and after SUMMARISER_ISOLATION_MAX_ATTEMPTS
# consecutive refusals the script hard-fails instead of backing off further.
# The engine root is the verified support directory (SUPPORT_SCRIPTS_DIR);
# every input has a default here because review_autofix.yml does not export
# one (unattended §8).
SUMMARISER_ISOLATION_REFUSED_RC=77
SUMMARISER_ISOLATION_MAX_ATTEMPTS="${SUMMARISER_ISOLATION_MAX_ATTEMPTS:-3}"
if ! [[ "${SUMMARISER_ISOLATION_MAX_ATTEMPTS}" =~ ^[0-9]+$ ]] || [ "${SUMMARISER_ISOLATION_MAX_ATTEMPTS}" -lt 1 ]; then
	echo "::warning::summariser (${PREFIX}): SUMMARISER_ISOLATION_MAX_ATTEMPTS must be a positive integer; defaulting to 3" >&2
	SUMMARISER_ISOLATION_MAX_ATTEMPTS=3
fi
summariser_sandbox_sh="${SUPPORT_SCRIPTS_DIR}/review_untrusted_sandbox.sh"
summariser_sandbox_unavailable=false
summariser_sandbox_cleanup()
{
	[ -n "${summariser_sandbox_root:-}" ] || return 0
	if ! REVIEW_SANDBOX_ROOT="${summariser_sandbox_root}" timeout --signal=TERM --kill-after=10s -- 30s \
		bash "${summariser_sandbox_sh}" cleanup >/dev/null 2>&1; then
		echo "::warning::summariser (${PREFIX}): review sandbox cleanup failed." >&2
	fi
	summariser_sandbox_root=""
}
summariser_engine_resolve()
{
	local engine_script="${SUPPORT_SCRIPTS_DIR}/ai_engine.sh" resolved_engine accounts
	if [ ! -f "${engine_script}" ] || [ -L "${engine_script}" ]; then
		printf 'codex\n'
		return 0
	fi
	resolved_engine="$(AI_ENGINE_MODEL_HINT="${SUMMARISER_MODEL}" AI_ENGINE_EFFORT_HINT="${SUMMARISER_REASONING}" \
		bash -c 'source "$0" >/dev/null 2>&1 || exit 2; ai_engine_for_role SUMMARISER' "${engine_script}" || true)"
	if [ "${resolved_engine}" != "claude" ]; then
		printf 'codex\n'
		return 0
	fi
	# Without a pool credential the sandboxed Claude run can only exit 75
	# (no_credential) before any model call; skip the image build and start
	# with sandboxed OpenCode.
	accounts="$(bash -c 'source "$0" >/dev/null 2>&1 || exit 2; ai_engine_accounts' "${engine_script}" 2>/dev/null || true)"
	if [ -z "${accounts}" ]; then
		echo "AI_ENGINE_FALLBACK role=SUMMARISER reason=no_credential" >&2
		printf 'codex\n'
		return 0
	fi
	printf 'claude\n'
}
# Issue #11779: a snapshot size_limit/entry_limit rejection cannot change
# within this run (the PR tree is the same each attempt). Set only from a
# REVIEW_ISOLATION_LIMIT line the current prepare wrote; empty otherwise.
summariser_isolation_permanent_reason=""
# Print the REVIEW_ISOLATION_LIMIT line written into <file> after byte
# <offset> when it matches the fixed pattern exactly (tokens and digits only,
# so no repository text reaches the job log). The pattern must stay equal to
# reviewer_isolation_limit_line's in review_run_reviewers.sh. Always returns 0.
summariser_isolation_limit_line()
{
	local limit_file="$1" limit_offset="${2:-0}"
	case "${limit_offset}" in
		''|*[!0-9]*) limit_offset=0 ;;
	esac
	[ -f "${limit_file}" ] || return 0
	tail -c +"$((limit_offset + 1))" "${limit_file}" 2>/dev/null \
		| grep -m1 -E -x '^REVIEW_ISOLATION_LIMIT action=(snapshot|refresh) reason=(size_limit|entry_limit) limit=(files|bytes|entries)( (files|bytes|entries)=[0-9]{1,12}/[0-9]{1,12}){1,2}$' \
		2>/dev/null || true
	return 0
}
# One sandboxed attempt on <engine> (claude|codex); sets
# summariser_sandbox_unavailable=true when the sandbox could not be prepared.
summariser_sandbox_attempt()
{
	local sandbox_engine="$1" attempt_out="$2" attempt_err="$3" attempt_rc=0
	local prepare_err_offset=0 prepare_limit_line=""
	summariser_sandbox_unavailable=false
	summariser_isolation_permanent_reason=""
	if [ ! -f "${summariser_sandbox_sh}" ] || [ -L "${summariser_sandbox_sh}" ]; then
		summariser_sandbox_unavailable=true
		return 1
	fi
	prepare_err_offset="$(wc -c < "${attempt_err}" 2>/dev/null | tr -d '[:space:]' || true)"
	case "${prepare_err_offset}" in
		''|*[!0-9]*) prepare_err_offset=0 ;;
	esac
	if ! summariser_sandbox_root="$(timeout --signal=TERM --kill-after=10s -- "${SUMMARISER_CALL_TIMEOUT}" \
		bash "${summariser_sandbox_sh}" prepare-ephemeral "${sandbox_engine}" 2>>"${attempt_err}")" || [ -z "${summariser_sandbox_root}" ]; then
		summariser_sandbox_root=""
		summariser_sandbox_unavailable=true
		prepare_limit_line="$(summariser_isolation_limit_line "${attempt_err}" "${prepare_err_offset}")"
		if [ -n "${prepare_limit_line}" ]; then
			printf '%s\n' "${prepare_limit_line}" | tee -a "${log_file}" >&2
			if [[ "${prepare_limit_line}" =~ \ reason=(size_limit|entry_limit)\  ]]; then
				summariser_isolation_permanent_reason="${BASH_REMATCH[1]}"
			fi
		fi
		return 1
	fi
	REVIEW_SANDBOX_ROOT="${summariser_sandbox_root}" timeout --signal=TERM --kill-after=30s -- "${SUMMARISER_CALL_TIMEOUT}" \
		bash "${summariser_sandbox_sh}" run "${prompt_file}" "${attempt_out}" \
		"${SUMMARISER_MODEL}" "${SUMMARISER_REASONING}" "${summariser_opencode_config}" \
		"${sandbox_engine}" SUMMARISER read \
		< "${prompt_file}" >/dev/null 2>>"${attempt_err}" || attempt_rc=$?
	summariser_sandbox_cleanup
	return "${attempt_rc}"
}
summariser_engine_state="sandbox_opencode"
if [ "$(summariser_engine_resolve)" = "claude" ]; then
	summariser_engine_state="claude"
fi
# Refuse an attempt whose sandbox could not be used; never fall back to host.
summariser_isolation_refuse()
{
	local refused_engine="$1" refused_reason="$2"
	echo "::error::REVIEW_UTILITY_ISOLATION role=SUMMARISER engine=${refused_engine} outcome=refused reason=${refused_reason}" | tee -a "${log_file}" >&2
	return "${SUMMARISER_ISOLATION_REFUSED_RC}"
}
# One model attempt through the selected engine; output to <out>, stderr to <err>.
summariser_run_attempt()
{
	local attempt_out="$1" attempt_err="$2" attempt_rc=0
	if [ "${summariser_engine_state}" = "claude" ]; then
		summariser_sandbox_attempt claude "${attempt_out}" "${attempt_err}" || attempt_rc=$?
		if [ "${summariser_sandbox_unavailable}" = "true" ]; then
			: > "${attempt_out}"
			summariser_isolation_refuse claude sandbox_unavailable
			return $?
		elif [ "${attempt_rc}" -eq 80 ]; then
			# Claude capacity wait (issue #7370): no OpenCode fallback.
			echo "AI_ENGINE_CAPACITY_WAIT role=SUMMARISER outcome=deferred" | tee -a "${log_file}" >&2
			if [ -n "${GITHUB_ENV:-}" ]; then echo "AUTOFIX_FAILURE_REASON=claude_capacity" >> "${GITHUB_ENV}" || true; fi
			return 80
		elif [ "${attempt_rc}" -eq 75 ] || [ "${attempt_rc}" -eq 2 ]; then
			grep -E '^(AI_ENGINE_[A-Z_]+|CLAUDE_POOL) ' "${attempt_err}" >&2 || true
			if [ "${attempt_rc}" -eq 2 ]; then
				echo "AI_ENGINE_FALLBACK role=SUMMARISER reason=sandbox_helper_outdated" | tee -a "${log_file}" >&2
			fi
			summariser_engine_state="sandbox_opencode"
		else
			return "${attempt_rc}"
		fi
		: > "${attempt_out}"
		attempt_rc=0
	fi
	summariser_sandbox_attempt codex "${attempt_out}" "${attempt_err}" || attempt_rc=$?
	if [ "${summariser_sandbox_unavailable}" = "true" ]; then
		: > "${attempt_out}"
		summariser_isolation_refuse codex sandbox_unavailable
		return $?
	fi
	if [ "${attempt_rc}" -eq 2 ]; then
		: > "${attempt_out}"
		summariser_isolation_refuse codex sandbox_helper_outdated
		return $?
	fi
	return "${attempt_rc}"
}

# ── Retry loop (10 attempts, exponential backoff 5s→1280s, hard-fail) ────
# Backoff base=5s doubles each failure (5,10,20,40,80,160,320,640,1280); no
# cap. Sentinel is polled every 2s during the sleep so a PR close mid-retry
# exits cleanly without waiting the full remaining delay.
SUMMARISER_MAX_ATTEMPTS=10
SUMMARISER_BACKOFF_BASE_SECS=5
log_file="${RUNTIME_DIR}/summariser_${PREFIX}.log"
: > "${log_file}"

# Interruptible sleep: sleep ${1} seconds total in 2s chunks, bailing out
# early (exit 0 from the script) if the PR-closed sentinel appears.
sentinel_aware_sleep()
{
	local total="$1"
	local slept=0
	local step
	while [ "${slept}" -lt "${total}" ]; do
		if [ -n "${PR_NUMBER:-}" ] && [ -f "/tmp/pr_closed_sentinel_${PR_NUMBER}" ]; then
			echo "summariser (${PREFIX}): PR #${PR_NUMBER} closed during backoff (after ${slept}s of ${total}s) — exiting cleanly." | tee -a "${log_file}" >&2
			mkdir -p "$(dirname "${OUTPUT}")"
			printf '(No consensus — PR closed during review.)\n' > "${OUTPUT}"
			exit 0
		fi
		step=$(( total - slept ))
		if [ "${step}" -gt 2 ]; then
			step=2
		fi
		sleep "${step}"
		slept=$(( slept + step ))
	done
}

attempt=1
last_rc=0
isolation_refusals=0
while [ "${attempt}" -le "${SUMMARISER_MAX_ATTEMPTS}" ]; do
	if [ -n "${PR_NUMBER:-}" ] && [ -f "/tmp/pr_closed_sentinel_${PR_NUMBER}" ]; then
		echo "summariser (${PREFIX}): PR #${PR_NUMBER} closed mid-retry — exiting cleanly." | tee -a "${log_file}" >&2
		mkdir -p "$(dirname "${OUTPUT}")"
		printf '(No consensus — PR closed during review.)\n' > "${OUTPUT}"
		exit 0
	fi

	tmp_stdout="$(mktemp)"
	tmp_stderr="$(mktemp)"
	echo "summariser (${PREFIX}): attempt ${attempt}/${SUMMARISER_MAX_ATTEMPTS} — model=${SUMMARISER_MODEL} reasoning=${SUMMARISER_REASONING}" | tee -a "${log_file}"

	last_rc=0
	if command -v sanitize_codex_prompt_file >/dev/null 2>&1; then
		sanitize_codex_prompt_file "${prompt_file}"
	fi
	summariser_run_attempt "${tmp_stdout}" "${tmp_stderr}" || last_rc=$?

	clean_stdout="${tmp_stdout}.ansi-clean"
	if opencode_strip_ansi < "${tmp_stdout}" > "${clean_stdout}"; then
		mv "${clean_stdout}" "${tmp_stdout}"
	else
		rm -f "${clean_stdout}"
	fi
	clean_stderr="${tmp_stderr}.ansi-clean"
	if opencode_strip_ansi < "${tmp_stderr}" > "${clean_stderr}"; then
		mv "${clean_stderr}" "${tmp_stderr}"
	else
		rm -f "${clean_stderr}"
	fi

	# Append stderr tail for diagnostics regardless of outcome.
	{
		echo "----- attempt ${attempt} stderr tail -n 40 -----"
		tail -n 40 "${tmp_stderr}" 2>/dev/null | sed 's/^/  | /'
		echo "--------------------------------------------"
	} >> "${log_file}"

	if [ "${last_rc}" -eq 0 ] && [ -s "${tmp_stdout}" ]; then
		mkdir -p "$(dirname "${OUTPUT}")"
		mv "${tmp_stdout}" "${OUTPUT}"
		rm -f "${tmp_stderr}"
		echo "summariser (${PREFIX}): success on attempt ${attempt}; output_bytes=$(wc -c < "${OUTPUT}")" | tee -a "${log_file}"
		exit 0
	fi

	if [ "${last_rc}" -eq 124 ] || [ "${last_rc}" -eq 137 ]; then
		echo "summariser (${PREFIX}): attempt ${attempt} timed out after ${SUMMARISER_CALL_TIMEOUT}s." | tee -a "${log_file}" >&2
	elif [ "${last_rc}" -ne 0 ]; then
		echo "summariser (${PREFIX}): attempt ${attempt} exited rc=${last_rc}." | tee -a "${log_file}" >&2
	else
		echo "summariser (${PREFIX}): attempt ${attempt} produced empty stdout (OpenCode returned 0 but emitted no final message)." | tee -a "${log_file}" >&2
	fi

	rm -f "${tmp_stdout}" "${tmp_stderr}"

	if [ "${last_rc}" -eq 80 ]; then
		# Claude capacity wait (issue #7370): it cannot clear within this job,
		# so no backoff and no failure alert; the run pauses as claude_capacity.
		echo "summariser (${PREFIX}): Claude pool at capacity; stopping without retry." | tee -a "${log_file}" >&2
		exit 1
	fi

	# A refused (sandbox-unavailable) attempt is usually deterministic, so cap
	# consecutive refusals instead of spending the full backoff schedule.
	if [ "${last_rc}" -eq "${SUMMARISER_ISOLATION_REFUSED_RC}" ]; then
		isolation_refusals=$(( isolation_refusals + 1 ))
		# Issue #11779: a snapshot limit rejection is the same on every attempt.
		if [ -n "${summariser_isolation_permanent_reason}" ]; then
			echo "::error::summariser (${PREFIX}): review sandbox snapshot rejected (reason=${summariser_isolation_permanent_reason}); the rejection cannot change within this run, so not retrying and refusing to run on the host. See ${log_file}." >&2
			opencode_emit_failure_alert review_summariser reviewer "${SUMMARISER_MODEL}" "${SUMMARISER_ISOLATION_REFUSED_RC}" isolation_unavailable || true
			exit 1
		fi
		if [ "${isolation_refusals}" -ge "${SUMMARISER_ISOLATION_MAX_ATTEMPTS}" ]; then
			echo "::error::summariser (${PREFIX}): review sandbox unavailable for ${isolation_refusals} consecutive attempt(s); refusing to run on the host. See ${log_file}." >&2
			opencode_emit_failure_alert review_summariser reviewer "${SUMMARISER_MODEL}" "${SUMMARISER_ISOLATION_REFUSED_RC}" isolation_unavailable || true
			exit 1
		fi
	else
		isolation_refusals=0
	fi

	# Sleep before the next attempt (skip after the final attempt).
	if [ "${attempt}" -lt "${SUMMARISER_MAX_ATTEMPTS}" ]; then
		backoff_secs=$(( SUMMARISER_BACKOFF_BASE_SECS * (1 << (attempt - 1)) ))
		echo "summariser (${PREFIX}): backing off ${backoff_secs}s before attempt $(( attempt + 1 ))/${SUMMARISER_MAX_ATTEMPTS}." | tee -a "${log_file}" >&2
		sentinel_aware_sleep "${backoff_secs}"
	fi

	attempt=$(( attempt + 1 ))
done

echo "::error::summariser (${PREFIX}): all ${SUMMARISER_MAX_ATTEMPTS} attempts failed (last rc=${last_rc}). See ${log_file}." >&2
opencode_emit_failure_alert review_summariser reviewer "${SUMMARISER_MODEL}" "${last_rc:-1}" attempts_exhausted || true
# Hard-fail so the workflow job enters failure() and the existing
# "Telegram failure" step at review_autofix.yml:4196-4220 alerts the operator.
exit 1
