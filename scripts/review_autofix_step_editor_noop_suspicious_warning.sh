#!/usr/bin/env bash
# Body of the "Telegram editor-noop-suspicious warning" step in
# .github/workflows/review_autofix.yml, moved out of the workflow to keep it
# under the 430,000-byte ceiling in
# tests/test_review_autofix_review_pipeline_contract.py (PR #9944; GitHub
# never starts runs for a workflow file over 512,000 bytes). The step sources
# this file in its own shell, so the step's if: and env: stay in the
# workflow; edit those there. GitHub does not substitute workflow expressions
# in a sourced script, so the step passes github.server_url,
# github.repository and github.run_id in as AUTOFIX_STEP_SERVER_URL,
# AUTOFIX_STEP_REPOSITORY and AUTOFIX_STEP_RUN_ID; they default to the
# runner's GITHUB_* values when unset.
set -euo pipefail
AUTOFIX_STEP_SERVER_URL="${AUTOFIX_STEP_SERVER_URL:-${GITHUB_SERVER_URL:-https://github.com}}"
AUTOFIX_STEP_REPOSITORY="${AUTOFIX_STEP_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
AUTOFIX_STEP_RUN_ID="${AUTOFIX_STEP_RUN_ID:-${GITHUB_RUN_ID:-}}"
source "${SUPPORT_SCRIPTS_DIR}/tg_helpers.sh"
source "${SUPPORT_SCRIPTS_DIR}/gh_helpers.sh" 2>/dev/null || true
type gh_retry >/dev/null 2>&1 || gh_retry() { "$@"; }
PR_URL="${AUTOFIX_STEP_SERVER_URL}/${AUTOFIX_STEP_REPOSITORY}/pull/${PR_NUMBER}"
RUN_URL="${AUTOFIX_STEP_SERVER_URL}/${AUTOFIX_STEP_REPOSITORY}/actions/runs/${AUTOFIX_STEP_RUN_ID}"

# Issue #11528: infra re-review inputs. EDITOR_INFRA_FAILURE_REASON is the
# "Classify infra-failed review round" step's reason (no_credential,
# all_gated, broker_refused_*); empty or unset (an older workflow) keeps the
# legacy branches. Both values are validated before they reach a marker.
editor_infra_reason=""
if [[ "${EDITOR_INFRA_FAILURE_REASON:-}" =~ ^[a-z0-9_]{1,64}$ ]]; then
  editor_infra_reason="${EDITOR_INFRA_FAILURE_REASON}"
fi
editor_infra_head="$(printf '%s' "${AUTOFIX_FAILURE_HEAD_SHA:-}" | tr '[:upper:]' '[:lower:]')"
[[ "${editor_infra_head}" =~ ^[0-9a-f]{40}$ ]] || editor_infra_head=""
editor_infra_run="${AUTOFIX_STEP_RUN_ID:-}"
[[ "${editor_infra_run}" =~ ^[0-9]+$ ]] || editor_infra_run="0"
# The classifier (review_round_infra_failure_reason) also reports a refused
# reviewer slot, so a no_credential / all_gated reason only selects the infra
# branch with editor-specific evidence: a REVIEW_EDITOR refusal record in the
# fallback-records TSV or the editor stage's own refusal line. broker_refused_*
# is round-wide (the Claude pool step refused, so no Claude editor ran) and
# needs no editor evidence. Without evidence the legacy real-failure branches
# run. The classifier prints the first matching record of any REVIEW* role,
# so in a mixed round (a reviewer slot all_gated, the editor no_credential)
# its reason can differ from the editor's: any infra-class editor refusal
# counts, and the marker then names the editor's own reason.
editor_infra_evidence="false"
if [[ "${editor_infra_reason}" =~ ^broker_refused_[a-z0-9_]+$ ]]; then
  editor_infra_evidence="true"
elif [ -n "${editor_infra_reason}" ]; then
  editor_infra_own_reason=""
  editor_infra_records="${AI_ENGINE_FALLBACK_RECORDS_FILE:-${RUNNER_TEMP:-/tmp}/ai-engine-fallback-records.tsv}"
  if [ -f "${editor_infra_records}" ] && [ ! -L "${editor_infra_records}" ]; then
    editor_infra_own_reason="$(awk -F '\t' -v r="${editor_infra_reason}" '$1 == "v1" && $3 == "REVIEW_EDITOR" && ($4 == r || $4 == "no_credential" || $4 == "all_gated") && ($6 == "refused" || $6 == "wait") { print $4; exit }' "${editor_infra_records}" 2>/dev/null || true)"
  fi
  if [ -z "${editor_infra_own_reason}" ] && [ -n "${RUNTIME_DIR:-}" ] && [ -f "${RUNTIME_DIR}/editor_stage_stderr.txt" ] && [ ! -L "${RUNTIME_DIR}/editor_stage_stderr.txt" ]; then
    editor_infra_own_reason="$(grep -oE "^(::error::)?AI_ENGINE_FALLBACK_REFUSED role=REVIEW_EDITOR reason=(${editor_infra_reason}|no_credential|all_gated)([^a-z0-9_]|\$)" "${RUNTIME_DIR}/editor_stage_stderr.txt" 2>/dev/null \
      | head -n 1 | sed -E 's/.* reason=([a-z0-9_]+).*/\1/' || true)"
  fi
  if [[ "${editor_infra_own_reason}" =~ ^[a-z0-9_]{1,64}$ ]]; then
    editor_infra_evidence="true"
    editor_infra_reason="${editor_infra_own_reason}"
  fi
fi
editor_infra_branch="false"
if [ -n "${editor_infra_reason}" ] && [ -n "${editor_infra_head}" ] && [ "${editor_infra_evidence}" = "true" ] && [ "${EDITOR_NOOP_REFUSAL:-false}" != "true" ]; then
  editor_infra_branch="true"
fi
# The infra failure marker uses reason editor_infra_failed, which the
# identical-failure cap (count_identical_failures) never counts, so the
# re-dispatched reviews on this head are not stopped before the editor runs.
autofix_failure_reason_args=()
if [ "${editor_infra_branch}" = "true" ]; then
  autofix_failure_reason_args=(--failure-reason editor_infra_failed)
fi

# review-autofix-failure:v1 marker for the gate's identical-failure
# fingerprint cap. Same evidence files and reason precedence as
# "Assemble failure evidence", so every failure comment of one run
# carries one fingerprint. Empty when the helper is unavailable.
AUTOFIX_FAILURE_MARKER_SUFFIX=""
if [ -n "${AUTOFIX_FAILURE_HEAL_PY:-}" ] && [ -f "${AUTOFIX_FAILURE_HEAL_PY}" ]; then
  autofix_failure_marker_line="$(PYTHONDONTWRITEBYTECODE=1 python3 "${AUTOFIX_FAILURE_HEAL_PY}" autofix-failure-fingerprint \
    --summary-line-file "${RUNTIME_DIR:-}/review_autofix_run_summary_line.txt" \
    --evidence-file "${RUNTIME_DIR:-}/reviewers_failure_evidence.txt" \
    --evidence-file "${RUNTIME_DIR:-}/sandbox_prepare_failure_evidence.txt" \
    --evidence-file "${RUNTIME_DIR:-}/editor_stage_stderr.txt" \
    --evidence-file "${RUNTIME_DIR:-}/collect_metadata_stderr.txt" \
    --evidence-file "${RUNTIME_DIR:-}/review_autofix_run_summary_line.txt" \
    --head-sha "${AUTOFIX_FAILURE_HEAD_SHA:-}" \
    --support-sha "${REVIEW_SUPPORT_SHA:-}" \
    --run-id "${GITHUB_RUN_ID:-}" ${autofix_failure_reason_args[@]+"${autofix_failure_reason_args[@]}"} 2>/dev/null | sed -n 's/^marker=//p' | head -n 1 || true)"
  if [ -n "${autofix_failure_marker_line}" ]; then
    AUTOFIX_FAILURE_MARKER_SUFFIX=$'\n\n'"${autofix_failure_marker_line}"
  fi
fi

# Branch the operator-facing alert on EDITOR_NOOP_REFUSAL (set by
# the "Validate editor no-op disposition" step's Check 1b when the
# editor model returns a safety-policy refusal). A refusal is
# transient — re-running after the provider-side prompt cache
# expires usually clears it — so the alert points the operator at a
# re-run instead of the generic "editor failed silently / audit
# inconsistent" causes, which do not apply to a refusal. The flag
# was added for exactly this branch (see
# probably_unnecessary_but_read_if_stuck.md §20.10.1). Auto-merge
# stays blocked in both branches (the EDITOR_NOOP_SUSPICIOUS gate is
# unchanged — a refusal always also sets SUSPICIOUS=true via Check
# 1). The PR comment BODY keeps the "⚠️ **Editor no-op suspicious**"
# literal in BOTH branches because the orchestrator-poll
# noop-suspicious recovery sweep (scripts/orchestrate_poll_process.sh)
# greps PR comments for it to auto-re-dispatch the run — which is
# precisely the remediation a refusal needs. Dropping it from the
# refusal branch would strand refusal PRs (no auto-re-dispatch, no
# force-merge). Do NOT rename the flags or that literal (CLAUDE.md §6).
# Attempt count and the final attempt's provider error, shared by the infra
# and recoverable branches below (see the recoverable branch comment).
editor_attempts=0
editor_last_error=""
if [ -n "${PREVIOUS_REVIEWS_DIR:-}" ] && [ -d "${PREVIOUS_REVIEWS_DIR}" ]; then
  editor_attempts="$(ls -1 "${PREVIOUS_REVIEWS_DIR}"/editor_attempt_*.err 2>/dev/null | wc -l | tr -d '[:space:]' || true)"
  last_err_file="$(ls -1 "${PREVIOUS_REVIEWS_DIR}"/editor_attempt_*.err 2>/dev/null | sort -V | tail -n 1 || true)"
  if [ -n "${last_err_file}" ] && [ -s "${last_err_file}" ]; then
    editor_last_error="$(grep -aE '^Error: ' "${last_err_file}" | tail -n 1 | tr -d '\r\140' | cut -c1-240 || true)"
    if [ -z "${editor_last_error}" ]; then
      editor_last_error="$(grep -aoE 'level=ERROR .*error="[^"]*"' "${last_err_file}" | tail -n 1 | sed -E 's/.*error="([^"]*)".*/\1/' | tr -d '\140' | cut -c1-240 || true)"
    fi
  fi
fi
[ -n "${editor_last_error}" ] || editor_last_error="not captured — see the editor step log of the linked run"
attempts_label="every attempt"
if [ "${editor_attempts:-0}" -eq 1 ] 2>/dev/null; then
  attempts_label="1 attempt"
elif [ "${editor_attempts:-0}" -gt 1 ] 2>/dev/null; then
  attempts_label="all ${editor_attempts} attempts"
fi

if [ "${EDITOR_NOOP_REFUSAL:-false}" = "true" ]; then
  MSG="⚠️ Editor safety-policy refusal: #${PR_NUMBER}"
  MSG+=$'\n'
  MSG+="Editor model returned a safety-policy refusal — no changes applied."
  MSG+=$'\n'
  MSG+="Auto-merge blocked. Re-run is likely to succeed once the provider-side cache expires."
  MSG+=$'\n'
  MSG+="PR: ${PR_URL}"
  MSG+=$'\n'
  MSG+="Run: ${RUN_URL}"
  tg_send_tracked "${PR_NUMBER}" "${MSG}" "DEBUG"

  BODY="⚠️ **Editor no-op suspicious** — the editor model returned a safety-policy refusal (safety filter), so no fix was applied this pass."
  BODY+=$'\n\n'
  BODY+="This is typically transient. Re-running the AI Review workflow after the provider-side prompt cache expires usually clears it; manual review is only needed if the refusal recurs."
  BODY+=$'\n'
  BODY+="Auto-merge has been **blocked**."
  BODY+="${AUTOFIX_FAILURE_MARKER_SUFFIX}"
  gh_retry gh api "repos/${AUTOFIX_STEP_REPOSITORY}/issues/${PR_NUMBER}/comments" -f body="${BODY}" >/dev/null 2>&1 || true
elif [ "${editor_infra_branch}" = "true" ]; then
  # Issue #11528: every editor attempt failed for an infrastructure reason
  # (the infra_round classifier), so this head was never reviewed. The
  # orchestrator's no-op recovery sweep (scripts/orchestrate_poll_process.sh)
  # reads the own-line ai:noop-infra-rereview:v1 marker, posted by the
  # pipeline login only, and re-dispatches the review on this head instead of
  # running the force-merge gates; after its cap it labels ai:needs-human.
  # The marker sits before the trailing review-autofix-failure:v1 marker.
  MSG="⚠️ Editor infra failure on ${attempts_label}: #${PR_NUMBER}"
  MSG+=$'\n'
  MSG+="Infrastructure failure (${editor_infra_reason}); the PR was not reviewed this pass. Last provider error: ${editor_last_error}"
  MSG+=$'\n'
  MSG+="Auto-merge blocked. The no-op recovery sweep re-runs the review on this head until 3 runs have failed this way, then up to 3 more times after 1h, 2h and 4h, then labels the PR ai:needs-human."
  MSG+=$'\n'
  MSG+="PR: ${PR_URL}"
  MSG+=$'\n'
  MSG+="Run: ${RUN_URL}"
  tg_send_tracked "${PR_NUMBER}" "${MSG}" "DEBUG"

  BODY="⚠️ **Editor no-op suspicious** — every editor attempt (${attempts_label}) failed for an infrastructure reason (\`${editor_infra_reason}\`), so this PR was not reviewed this pass."
  BODY+=$'\n\n'
  BODY+="Last provider error from the final attempt: \`${editor_last_error}\`"
  BODY+=$'\n\n'
  BODY+="Auto-merge has been **blocked**. The orchestrator's no-op recovery sweep re-runs the review on this head commit until 3 runs have failed this way, then up to 3 more times after waits of 1h, 2h and 4h. If every retry fails, the PR is labelled \`ai:needs-human\`. A push starts a fresh review."
  BODY+=$'\n\n'
  BODY+="<!-- ai:noop-infra-rereview:v1 head=${editor_infra_head} reason=${editor_infra_reason} run=${editor_infra_run} -->"
  BODY+="${AUTOFIX_FAILURE_MARKER_SUFFIX}"
  gh_retry gh api "repos/${AUTOFIX_STEP_REPOSITORY}/issues/${PR_NUMBER}/comments" -f body="${BODY}" >/dev/null 2>&1 || true
elif [ "${EDITOR_NOOP_RECOVERABLE_FAILURE:-false}" = "true" ]; then
  # Every editor attempt failed and review_apply_fixes.sh wrote
  # the recoverable_failure partial-finalize summary (validator
  # Check 1c). The editor produced no output, so "claimed no
  # changes needed" would misdirect the operator; name the
  # attempt count and the final attempt's provider error
  # instead. Observed on PR #4077 (runs 34692519987,
  # 34700918528, 34702442346): the broker answered HTTP 429 on
  # every attempt for 21 consecutive runs while the alert kept
  # asking for a "manual review or re-run". The attempt stderr
  # files are the editor_attempt_<n>.err copies the retry loop
  # leaves in PREVIOUS_REVIEWS_DIR; only the final `Error:` line
  # (or the last opencode level=ERROR value) is quoted, clipped
  # to 240 characters, never the whole stderr.
  MSG="⚠️ Editor failed on ${attempts_label}: #${PR_NUMBER}"
  MSG+=$'\n'
  MSG+="No editor output was produced (recoverable failure). Last provider error: ${editor_last_error}"
  MSG+=$'\n'
  MSG+="Auto-merge blocked. The no-op recovery sweep re-runs the review until 3 runs in a row end this way, then the force-merge fallback merges the PR or leaves it for human review; if the same error recurs the cause needs a fix, not a re-run."
  MSG+=$'\n'
  MSG+="PR: ${PR_URL}"
  MSG+=$'\n'
  MSG+="Run: ${RUN_URL}"
  tg_send_tracked "${PR_NUMBER}" "${MSG}" "DEBUG"

  BODY="⚠️ **Editor no-op suspicious** — the editor failed on ${attempts_label} and produced no output (recoverable failure), so no fix was applied this pass."
  BODY+=$'\n\n'
  BODY+="Last provider error from the final attempt: \`${editor_last_error}\`"
  BODY+=$'\n\n'
  BODY+="Auto-merge has been **blocked**. The orchestrator's no-op recovery sweep re-runs the review until 3 runs in a row end this way; after that the force-merge fallback either merges the PR or leaves it for human review. If the same error recurs, inspect the editor step log of the linked run — a re-run will not clear a deterministic failure."
  BODY+="${AUTOFIX_FAILURE_MARKER_SUFFIX}"
  gh_retry gh api "repos/${AUTOFIX_STEP_REPOSITORY}/issues/${PR_NUMBER}/comments" -f body="${BODY}" >/dev/null 2>&1 || true
else
  MSG="⚠️ Editor no-op suspicious: #${PR_NUMBER}"
  MSG+=$'\n'
  MSG+="Editor claimed no changes needed but disposition could not be verified."
  MSG+=$'\n'
  MSG+="Auto-merge blocked. The no-op recovery sweep re-dispatches the review automatically."
  MSG+=$'\n'
  MSG+="PR: ${PR_URL}"
  MSG+=$'\n'
  MSG+="Run: ${RUN_URL}"
  # DEBUG for all three no-op branches: the orchestrator's no-op
  # recovery sweep (or, for orchestrator sub-issue PRs, the stall
  # ladder) re-dispatches; its force-merge gate failures page once.
  tg_send_tracked "${PR_NUMBER}" "${MSG}" "DEBUG"

  BODY="⚠️ **Editor no-op suspicious** — the editor claimed no changes were needed but the disposition could not be verified."
  BODY+=$'\n\n'
  BODY+="Possible causes: editor failed silently, did not read reviewer files, or audit counts are inconsistent."
  BODY+=$'\n'
  BODY+="Auto-merge has been **blocked**. The orchestrator's no-op recovery sweep re-runs the review until 3 runs in a row end this way; after that the force-merge fallback either merges the PR or leaves it for human review."
  BODY+="${AUTOFIX_FAILURE_MARKER_SUFFIX}"
  gh_retry gh api "repos/${AUTOFIX_STEP_REPOSITORY}/issues/${PR_NUMBER}/comments" -f body="${BODY}" >/dev/null 2>&1 || true
fi
