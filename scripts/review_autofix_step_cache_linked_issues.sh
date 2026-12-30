#!/usr/bin/env bash
# Body of the "Cache linked issues references" step in
# .github/workflows/review_autofix.yml, moved out of the workflow to keep it
# at or under 380,000 bytes, well under the 430,000-byte contract-test
# ceiling and GitHub's 512,000-byte workflow file limit (#12447). The step
# sources this file in its own shell, so the step's id:, if: and env: stay in
# the workflow; edit those there.
set -euo pipefail
# Restore the inline step's shell options (bash -e only; #12447).
set +u +o pipefail
set +e
# Reuse LINKED_ISSUES_JSON from the early "Collect PR metadata" step
# which already fetched closingIssuesReferences via GraphQL (with
# title+body). Treat any set value (including "[]") as cached to
# avoid duplicate API calls in the common no-linked-issues case.
if [ -n "${LINKED_ISSUES_JSON+x}" ]; then
  if [ -n "${LINKED_ISSUES_JSON:-}" ] && [ "${LINKED_ISSUES_JSON}" != "[]" ]; then
    _linked_count="$(printf '%s' "${LINKED_ISSUES_JSON}" | jq -r 'length' 2>/dev/null || echo '0')"
    _linked_numbers="$(printf '%s' "${LINKED_ISSUES_JSON}" | jq -r '[.[].number] | join(", ")' 2>/dev/null || true)"
    if [ -n "${_linked_numbers}" ]; then
      echo "Linked issues already cached from early fetch: count=${_linked_count}; numbers=${_linked_numbers}"
    else
      echo "Linked issues already cached from early fetch: count=${_linked_count}"
    fi
  else
    echo "Linked issues already cached from early fetch."
  fi
else
  if [ -n "${SUPPORT_SCRIPTS_DIR:-}" ] && [ -f "${SUPPORT_SCRIPTS_DIR}/gh_helpers.sh" ]; then
    source "${SUPPORT_SCRIPTS_DIR}/gh_helpers.sh" 2>/dev/null || true
  fi
  type gh_retry >/dev/null 2>&1 || gh_retry() { "$@"; }
  if LINKED_ISSUES_JSON="$(gh_retry gh api graphql \
    -f owner="${REPOSITORY%/*}" \
    -f name="${REPOSITORY#*/}" \
    -F number="${PR_NUMBER}" \
    -f query='query($owner:String!, $name:String!, $number:Int!) { repository(owner:$owner, name:$name) { pullRequest(number:$number) { closingIssuesReferences(first: 50) { nodes { number } } } } }' \
    --jq '.data.repository.pullRequest.closingIssuesReferences.nodes // []')"; then
    :
  else
    echo "::warning::Failed to refresh linked issues references; proceeding with empty linked issue list."
    LINKED_ISSUES_JSON='[]'
  fi
  LINKED_ISSUES_JSON="$(printf '%s' "${LINKED_ISSUES_JSON}" | jq -c '.' 2>/dev/null || echo '[]')"
  printf 'LINKED_ISSUES_JSON=%s\n' "${LINKED_ISSUES_JSON}" >> "$GITHUB_ENV"
fi
