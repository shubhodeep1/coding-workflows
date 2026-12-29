#!/usr/bin/env bash
# Body of the "Telegram editor-changes-lost warning" step in
# .github/workflows/review_autofix.yml, moved out of the workflow to keep it
# at or under 380,000 bytes, well under the 430,000-byte contract-test
# ceiling and GitHub's 512,000-byte workflow file limit (#12447). The step
# sources this file in its own shell, so the step's id:, if: and env: stay in
# the workflow; edit those there.
set -euo pipefail
# Restore the inline step's shell options (bash -e only; #12447).
set +u +o pipefail
source "${SUPPORT_SCRIPTS_DIR}/tg_helpers.sh"
source "${SUPPORT_SCRIPTS_DIR}/gh_helpers.sh" 2>/dev/null || true
type gh_retry >/dev/null 2>&1 || gh_retry() { "$@"; }
PR_URL="${GITHUB_SERVER_URL}/${GITHUB_REPOSITORY}/pull/${PR_NUMBER}"
RUN_URL="${GITHUB_SERVER_URL}/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID}"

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
    --run-id "${GITHUB_RUN_ID:-}" 2>/dev/null | sed -n 's/^marker=//p' | head -n 1 || true)"
  if [ -n "${autofix_failure_marker_line}" ]; then
    AUTOFIX_FAILURE_MARKER_SUFFIX=$'\n\n'"${autofix_failure_marker_line}"
  fi
fi

if [ "${CHANGES_LOST_REDISPATCHED:-false}" = "true" ]; then
  MSG="⚠️ Editor changes lost (retrying): #${PR_NUMBER}"
  MSG+=$'\n'
  MSG+="Editor tool calls failed to persist. Fresh review dispatched."
  MSG+=$'\n'
  MSG+="PR: ${PR_URL}"
  MSG+=$'\n'
  MSG+="Run: ${RUN_URL}"
  tg_send_tracked "${PR_NUMBER}" "${MSG}" "DEBUG"
elif [ "${CHANGES_LOST_REDISPATCHED:-}" = "skipped_peer_inflight" ]; then
  echo "Editor changes lost re-dispatch skipped; peer run already in flight."
else
  if [ "${CAN_PUSH:-}" = "true" ]; then
    MSG="⚠️ Editor changes lost (retry unavailable): #${PR_NUMBER}"
    MSG+=$'\n'
    MSG+="Automated retry could not continue safely. Auto-merge blocked."
    MSG+=$'\n'
    MSG+="PR: ${PR_URL}"
    MSG+=$'\n'
    MSG+="Run: ${RUN_URL}"
    tg_send_tracked "${PR_NUMBER}" "${MSG}" "CRITICAL"

    # Post a PR comment only when re-dispatch failed (human attention needed)
    BODY="⚠️ **Editor changes lost** — the editor reported making changes but no commit was produced."
    BODY+=$'\n\n'
    BODY+="Auto-merge has been **blocked**. Automated retry could not continue safely because the retry budget is unavailable or exhausted."
    # Name the editor-created paths the commit step dropped (with
    # the policy reason) so the cause is visible on the PR instead
    # of only deep in the run log.
    if [ -s "${REVIEW_REMOVED_NEW_FILES_FILE:-}" ]; then
      BODY+=$'\n\n'
      BODY+="The commit step removed these newly created paths before staging (path — reason):"
      BODY+=$'\n'
      while IFS=$'\t' read -r removed_path removed_reason; do
        [ -n "${removed_path}" ] || continue
        BODY+="- \`${removed_path}\` — ${removed_reason:-removed}"
        BODY+=$'\n'
      done < <(head -n 20 "${REVIEW_REMOVED_NEW_FILES_FILE}")
    fi
    BODY+=$'\n'
    BODY+="**Next steps:** re-run the review workflow manually or apply the changes from the editor summary above."
    BODY+=$'\n\n'
    BODY+="Run: ${RUN_URL}"
    BODY+="${AUTOFIX_FAILURE_MARKER_SUFFIX}"
    gh_retry gh api "repos/${GITHUB_REPOSITORY}/issues/${PR_NUMBER}/comments" -f body="${BODY}" >/dev/null 2>&1 || true
  else
    MSG="⚠️ Editor changes lost (push disabled): #${PR_NUMBER}"
    MSG+=$'\n'
    MSG+="Editor claimed changes but push is disabled (CAN_PUSH=${CAN_PUSH:-false}); changes cannot be committed to the PR."
    MSG+=$'\n'
    MSG+="PR: ${PR_URL}"
    MSG+=$'\n'
    MSG+="Run: ${RUN_URL}"
    tg_send_tracked "${PR_NUMBER}" "${MSG}" "WARNING"
  fi
fi
