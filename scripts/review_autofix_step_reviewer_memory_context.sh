#!/usr/bin/env bash
# Body of the "Retrieve reviewer memory context (fail-open)" step in
# .github/workflows/review_autofix.yml, moved out of the workflow to keep it
# at or under 380,000 bytes, well under the 430,000-byte contract-test
# ceiling and GitHub's 512,000-byte workflow file limit (#12447). The step
# sources this file in its own shell, so the step's id:, if: and env: stay in
# the workflow; edit those there.
set -euo pipefail
# Restore the inline step's shell options (bash -e only; #12447).
set +u +o pipefail
set +e

_write_memory_fallback() {
  printf 'AI MEMORY CONTEXT\nstatus: unavailable\n' > "${MEMORY_CONTEXT_FILE}"
}

_pr_body_file=""

if [ ! -s "${PR_META_FILE}" ]; then
  echo "::warning::PR metadata missing; writing fallback reviewer memory context"
  _write_memory_fallback
else
  _pr_title="$(jq -r '((.title // "") | if test("\\S") then . else "" end)' "${PR_META_FILE}" 2>/dev/null || echo "")"
  _pr_body_has_text="$(jq -r '((.body // "") | test("\\S"))' "${PR_META_FILE}" 2>/dev/null || echo false)"
  if [ -z "${_pr_title}" ] && [ "${_pr_body_has_text}" != "true" ]; then
    echo "::notice::Reviewer memory retrieval skipped: PR title/body are empty."
    _write_memory_fallback
  elif [ -f "${SUPPORT_SCRIPTS_DIR}/memory_helpers.sh" ]; then
    _pr_body_file="$(mktemp)"
    if ! jq -r '.body // ""' "${PR_META_FILE}" > "${_pr_body_file}" 2>/dev/null; then
      : > "${_pr_body_file}"
    fi
    # shellcheck disable=SC1091
    if source "${SUPPORT_SCRIPTS_DIR}/memory_helpers.sh"; then
      if declare -F memory_bootstrap >/dev/null 2>&1; then
        memory_bootstrap --require memory_retrieve
      fi
      if declare -F memory_retrieve >/dev/null 2>&1; then
        memory_retrieve "${MEMORY_CONTEXT_FILE}" \
          --role reviewer \
          --pr-number "${PR_NUMBER}" \
          --issue-title "${_pr_title}" \
          --issue-body-file "${_pr_body_file}"
      else
        echo "::warning::memory_retrieve helper unavailable; writing fallback reviewer memory context"
        _write_memory_fallback
      fi
    else
      echo "::warning::failed to source memory helper script; writing fallback reviewer memory context"
      _write_memory_fallback
    fi
  else
    echo "::warning::memory helper script missing; writing fallback reviewer memory context"
    _write_memory_fallback
  fi
fi

if [ -n "${_pr_body_file}" ]; then
  rm -f "${_pr_body_file}"
fi

true
