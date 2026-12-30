#!/usr/bin/env bash
# Body of the "Stage review-issue ledger for partial finalize cache save" step in
# .github/workflows/review_autofix.yml, moved out of the workflow to keep it
# at or under 380,000 bytes, well under the 430,000-byte contract-test
# ceiling and GitHub's 512,000-byte workflow file limit (#12447). The step
# sources this file in its own shell, so the step's id:, if: and env: stay in
# the workflow; edit those there.
set -euo pipefail
if [ -z "${RUNNER_TEMP:-}" ]; then
  echo "::warning::RUNNER_TEMP is unset; skipping review-issue ledger cache stage-out."
  exit 0
fi
ledger_cache_workspace_root="${REVIEW_LEDGER_STAGE_OUT_WORKSPACE_PATH:-}"
if [ -z "${ledger_cache_workspace_root}" ]; then
  echo "::warning::workspace_path is empty; skipping review-issue ledger cache stage-out."
  exit 0
fi
ledger_cache_staging_root="${RUNNER_TEMP}/review-ledger-cache/${GITHUB_REPOSITORY}/pr-${PR_NUMBER}"
ledger_cache_ledger_rel="${REVIEW_LEDGER_PATH:-}"
rm -rf "${ledger_cache_staging_root}"
mkdir -p "${ledger_cache_staging_root}"
ledger_cache_staged_entries=0
for ledger_cache_rel in .ai/review_issue_ledger .ai/review_runtime; do
  if [ -d "${ledger_cache_workspace_root}/${ledger_cache_rel}" ]; then
    mkdir -p "${ledger_cache_staging_root}/${ledger_cache_rel}"
    cp -a "${ledger_cache_workspace_root}/${ledger_cache_rel}/." "${ledger_cache_staging_root}/${ledger_cache_rel}/"
    ledger_cache_staged_entries=$((ledger_cache_staged_entries + 1))
  fi
done
if [ -n "${ledger_cache_ledger_rel}" ] && [ -f "${ledger_cache_workspace_root}/${ledger_cache_ledger_rel}" ]; then
  mkdir -p "$(dirname "${ledger_cache_staging_root}/${ledger_cache_ledger_rel}")"
  cp -a "${ledger_cache_workspace_root}/${ledger_cache_ledger_rel}" "${ledger_cache_staging_root}/${ledger_cache_ledger_rel}"
  ledger_cache_staged_entries=$((ledger_cache_staged_entries + 1))
fi
# Issue #11528: an infra-failed round (steps.infra_round) reviewed
# nothing, so its same-head partial resume state must not be cached:
# the next dispatch on this head would restore a terminal
# no_progress round and finalize without a review. Drop every
# same-head partial_finalize.json from the staged copy only.
if [ "${REVIEW_INFRA_ROUND_FAILED:-false}" = "true" ] && [[ "${AUTOFIX_FAILURE_HEAD_SHA:-}" =~ ^[0-9a-f]{40}$ ]] && [ -d "${ledger_cache_staging_root}/.ai/review_runtime/pr-${PR_NUMBER}" ]; then
  infra_resume_dropped=0
  while IFS= read -r -d '' infra_resume_marker; do
    if [ "$(jq -r '(.head_sha // "") | tostring | gsub("^\\s+|\\s+$"; "")' "${infra_resume_marker}" 2>/dev/null || true)" = "${AUTOFIX_FAILURE_HEAD_SHA}" ]; then
      rm -f "${infra_resume_marker}"
      infra_resume_dropped=$((infra_resume_dropped + 1))
    fi
  done < <(find "${ledger_cache_staging_root}/.ai/review_runtime/pr-${PR_NUMBER}" -path '*/round-*/partial_finalize.json' -type f -print0 2>/dev/null)
  echo "REVIEW_RESUME_INFRA_DROPPED pr=${PR_NUMBER} head=${AUTOFIX_FAILURE_HEAD_SHA} dropped=${infra_resume_dropped}"
fi
echo "REVIEW_LEDGER_CACHE_STAGE_OUT staged_entries=${ledger_cache_staged_entries} staging_root=${ledger_cache_staging_root} workspace_root=${ledger_cache_workspace_root}"
