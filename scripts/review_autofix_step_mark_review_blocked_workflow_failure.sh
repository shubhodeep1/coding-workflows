#!/usr/bin/env bash
# Body of the review_autofix.yml "Mark linked issues review-blocked (workflow failure)" step (sourced by
# the step; moved out to keep the workflow under GitHub's 512,000-byte limit).
set -euo pipefail
source "${SUPPORT_SCRIPTS_DIR}/gh_helpers.sh" 2>/dev/null || true
type gh_retry >/dev/null 2>&1 || gh_retry() { "$@"; }
if [ -f "${SUPPORT_SCRIPTS_DIR}/label_helpers.sh" ]; then
  source "${SUPPORT_SCRIPTS_DIR}/label_helpers.sh" 2>/dev/null || true
fi
if ! type ensure_label_exists >/dev/null 2>&1; then
  ensure_label_exists() {
    local label_name="$1"
    local repo="$2"
    # Metadata per label (.github/ai/label_contract.v1.json; values copied
    # from the catalog in scripts/label_helpers.sh, keep them in sync): this step
    # ensures ai:review-blocked and, for a resolver BLOCKED answer (issue
    # #11003), ai:review-autofix-failed.
    case "${label_name}" in
      ai:review-autofix-failed)
        gh_retry gh label create "${label_name}" --repo "${repo}" \
          --color "e11d48" --description "Review/autofix workflow failed before completing the review pass" \
          2>/dev/null || true
        ;;
      ai:review-blocked)
        gh_retry gh label create "${label_name}" --repo "${repo}" \
          --color "e11d48" --description "PR review/autofix could not resolve all issues — needs human intervention" \
          2>/dev/null || true
        ;;
      *)
        gh_retry gh label create "${label_name}" --repo "${repo}" \
          --color "1d76db" --description "AI workflow label" \
          2>/dev/null || true
        ;;
    esac
  }
fi
if ! type set_issue_phase_label_resilient >/dev/null 2>&1; then
  set_issue_phase_label_resilient() {
    local issue_number="$1"
    local target_label="$2"
    local repo="$3"
    ensure_label_exists "${target_label}" "${repo}" || true
    GH_RETRY_IDEMPOTENT=true gh_retry gh api -X POST "repos/${repo}/issues/${issue_number}/labels" \
      -f "labels[]=${target_label}" >/dev/null 2>&1 \
      || echo "::warning::Fallback label add failed for #${issue_number}."
  }
fi

# Resolver BLOCKED answer (issue #11003): hand the PR itself to the unblock
# judge with the existing stop label ai:review-autofix-failed (in its
# BLOCK_LABELS, on no heal trigger list). Linked issues are not labelled
# ai:review-blocked, so the review-blocked judge does not compete. The add is
# additive: the PR's other labels stay.
if [ "${AUTOFIX_FAILURE_REASON:-}" = "semantic_conflict" ] && [[ "${PR_NUMBER:-}" =~ ^[0-9]+$ ]]; then
  ensure_label_exists "ai:review-autofix-failed" "${REPOSITORY}" || true
  echo "Setting ai:review-autofix-failed on PR #${PR_NUMBER} (resolver BLOCKED: semantic_conflict)"
  GH_RETRY_IDEMPOTENT=true gh_retry gh api -X POST "repos/${REPOSITORY}/issues/${PR_NUMBER}/labels" \
    -f "labels[]=ai:review-autofix-failed" >/dev/null 2>&1 \
    || echo "::warning::Could not add ai:review-autofix-failed to PR #${PR_NUMBER}; the identical-failure cap stays the backstop."
  exit 0
fi

ensure_label_exists "ai:review-blocked" "${REPOSITORY}" || true

ISSUE_NUMBERS="$(echo "${LINKED_ISSUES_JSON:-[]}" | jq -r '.[].number' 2>/dev/null || true)"

if [ -z "${ISSUE_NUMBERS}" ]; then
  ISSUE_NUMBERS="$(printf '%s' "${LINKED_ISSUE_FALLBACK_NUMBERS_JSON:-[]}" | jq -r '.[]' 2>/dev/null || true)"
fi

if [ -z "${ISSUE_NUMBERS}" ]; then
  # Fallback: strict current-repo closing-keyword refs and repo-scoped issue URLs/paths only.
  PR_DATA="$(jq -r '[.title // "", .body // ""] | join(" ")' "${PR_META_FILE}" 2>/dev/null || echo "")"
  if [ -z "$(printf '%s' "${PR_DATA}" | tr -d '[:space:]')" ]; then
    PR_DATA="$(gh_retry gh api "repos/${REPOSITORY}/pulls/${PR_NUMBER}" --jq '.title + " " + (.body // "")' 2>/dev/null || echo "")"
  fi
  if type extract_repo_scoped_issue_refs_from_text >/dev/null 2>&1; then
    ISSUE_NUMBERS="$(extract_repo_scoped_issue_refs_from_text "${REPOSITORY}" "${PR_DATA}" || true)"
  else
    ISSUE_NUMBERS=""
  fi
  if [ -z "${ISSUE_NUMBERS}" ]; then
    # Repeated reviewer failure on an issue-less PR (issue #9533): neither
    # closingIssuesReferences nor the fallback numbers nor the PR title/body
    # name an issue, so label the PR itself, like the fingerprint-cap-block
    # job does. LINKED_ISSUES_JSON must be exactly [] (unset or unparseable
    # keeps the legacy no-op).
    if [ "${AUTOFIX_REVIEWERS_FAILED_REPEATED:-false}" = "true" ] && [[ "${PR_NUMBER:-}" =~ ^[0-9]+$ ]] \
      && [ -n "${LINKED_ISSUES_JSON:-}" ] \
      && printf '%s' "${LINKED_ISSUES_JSON}" | jq -e 'type == "array" and length == 0' >/dev/null 2>&1; then
      echo "Setting ai:review-blocked on PR #${PR_NUMBER} (repeated reviewer failure, no linked issue)"
      set_issue_phase_label_resilient "${PR_NUMBER}" "ai:review-blocked" "${REPOSITORY}"
      exit 0
    fi
    echo "No linked issues found for PR #${PR_NUMBER} (even after body/title fallback)."
    exit 0
  fi
  echo "Found linked issues via PR body/title fallback: ${ISSUE_NUMBERS}"
fi

while IFS= read -r issue_number; do
  [ -n "${issue_number}" ] || continue
  echo "Setting ai:review-blocked on issue #${issue_number} (workflow failure)"
  set_issue_phase_label_resilient "${issue_number}" "ai:review-blocked" "${REPOSITORY}"
done <<< "${ISSUE_NUMBERS}"
