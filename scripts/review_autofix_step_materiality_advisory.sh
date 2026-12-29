#!/usr/bin/env bash
# Body of the "Post AI Materiality Advisory comment" step in
# .github/workflows/review_autofix.yml, moved out of the workflow to keep it
# at or under 380,000 bytes, well under the 430,000-byte contract-test
# ceiling and GitHub's 512,000-byte workflow file limit (#12447). The step
# sources this file in its own shell, so the step's id:, if: and env: stay in
# the workflow; edit those there.
set -euo pipefail

if [ ! -s "${AGENTS_MD_MATERIALITY_RESULT_FILE:-}" ]; then
  echo "AGENTS_MD_MATERIALITY: no result file; skipping advisory comment."
  exit 0
fi

advisory_required="$(jq -r '.advisory_required // false' "${AGENTS_MD_MATERIALITY_RESULT_FILE}" 2>/dev/null || echo false)"
if [ "${advisory_required}" != "true" ]; then
  echo "AGENTS_MD_MATERIALITY: advisory not required."
  exit 0
fi

if [ ! -s "${AGENTS_MD_MATERIALITY_COMMENT_FILE:-}" ]; then
  echo "::warning::AGENTS.md materiality advisory requested but comment body file is missing/empty; skipping."
  exit 0
fi

if [ ! -s "${PR_ISSUE_COMMENTS_FILE:-}" ]; then
  echo "::warning::PR_ISSUE_COMMENTS_FILE missing/empty; skipping AI Materiality Advisory comment."
  exit 0
fi

source "${SUPPORT_SCRIPTS_DIR}/gh_helpers.sh" 2>/dev/null || true
type gh_retry >/dev/null 2>&1 || gh_retry() { "$@"; }

comment_marker="$(jq -r '.comment_marker // "<!-- AI_MATERIALITY_ADVISORY_V1 -->"' "${AGENTS_MD_MATERIALITY_RESULT_FILE}" 2>/dev/null || echo '<!-- AI_MATERIALITY_ADVISORY_V1 -->')"
existing_comment_id="$(jq -r --arg marker "${comment_marker}" '([.[] | select(((.body // "") | contains($marker))) | {id: ((.id // 0) | tonumber), body: (.body // "")}] | sort_by(.id) | last | .id) // empty' "${PR_ISSUE_COMMENTS_FILE}" 2>/dev/null || echo "")"
existing_comment_body="$(jq -r --arg marker "${comment_marker}" '([.[] | select(((.body // "") | contains($marker))) | {id: ((.id // 0) | tonumber), body: (.body // "")}] | sort_by(.id) | last | .body) // ""' "${PR_ISSUE_COMMENTS_FILE}" 2>/dev/null || echo "")"
if [ -n "${existing_comment_id}" ] && [ "${existing_comment_body}" = "$(cat "${AGENTS_MD_MATERIALITY_COMMENT_FILE}")" ]; then
  echo "AGENTS_MD_MATERIALITY: advisory comment already up to date (#${existing_comment_id})."
  exit 0
fi

payload="$(mktemp)"
jq -n --rawfile body "${AGENTS_MD_MATERIALITY_COMMENT_FILE}" '{body: $body}' > "${payload}"

if [ -n "${existing_comment_id}" ] && [[ "${existing_comment_id}" =~ ^[0-9]+$ ]]; then
  if gh_retry gh api -X PATCH "repos/${GITHUB_REPOSITORY}/issues/comments/${existing_comment_id}" --input "${payload}" >/dev/null 2>&1; then
    echo "AGENTS_MD_MATERIALITY: refreshed advisory comment #${existing_comment_id}."
    rm -f "${payload}"
    exit 0
  fi
  echo "::warning::Failed to refresh AI Materiality Advisory comment #${existing_comment_id}; will try posting a new advisory."
fi

# Fall back to GH_TOKEN only when GitHub refuses the job token
# (401/403): a POST is sent once, and resending after a timeout or
# 5xx could duplicate the advisory.
materiality_post_via_pat=true
if [ -n "${MATERIALITY_COMMENT_TOKEN:-}" ]; then
  materiality_post_err="$(mktemp)"
  if GH_TOKEN="${MATERIALITY_COMMENT_TOKEN}" gh_retry gh api -X POST "repos/${GITHUB_REPOSITORY}/issues/${PR_NUMBER}/comments" --input "${payload}" >/dev/null 2>"${materiality_post_err}"; then
    echo "AGENTS_MD_MATERIALITY: posted advisory comment (token=job)."
    materiality_post_via_pat=false
  elif ! grep -qiE 'HTTP 40[13]|Resource not accessible by integration|Bad credentials|Requires authentication' "${materiality_post_err}"; then
    cat "${materiality_post_err}" >&2 || true
    echo "::warning::Failed to post AI Materiality Advisory comment on PR #${PR_NUMBER} (job token, not resent)."
    materiality_post_via_pat=false
  fi
  rm -f "${materiality_post_err}"
fi
if [ "${materiality_post_via_pat}" = "true" ]; then
  if gh_retry gh api -X POST "repos/${GITHUB_REPOSITORY}/issues/${PR_NUMBER}/comments" --input "${payload}" >/dev/null 2>&1; then
    echo "AGENTS_MD_MATERIALITY: posted advisory comment (token=pat)."
  else
    echo "::warning::Failed to post AI Materiality Advisory comment on PR #${PR_NUMBER}."
  fi
fi
rm -f "${payload}"
