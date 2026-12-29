#!/usr/bin/env bash
# Body of the "Record reviewer consensus candidate in memory (fail-open)" step in
# .github/workflows/review_autofix.yml, moved out of the workflow to keep it
# at or under 380,000 bytes, well under the 430,000-byte contract-test
# ceiling and GitHub's 512,000-byte workflow file limit (#12447). The step
# sources this file in its own shell, so the step's id:, if: and env: stay in
# the workflow; edit those there.
set -euo pipefail
# Restore the inline step's shell options (bash -e only; #12447).
set +u +o pipefail
set +e

if [ ! -f "${SUPPORT_SCRIPTS_DIR}/memory_helpers.sh" ]; then
  echo "::warning::memory helper script missing; skipping consensus candidate record"
  exit 0
fi

if [ ! -s "${REVIEWER_CONSENSUS_FILE}" ]; then
  echo "::warning::reviewer consensus file missing/empty; skipping consensus candidate record"
  exit 0
fi

# shellcheck disable=SC1091
source "${SUPPORT_SCRIPTS_DIR}/memory_helpers.sh"

# REVIEWER_CONSENSUS_FILE is now a ledger produced by
# summarize_reviewer_consensus.sh. The CONSENSUS FINDINGS and
# CONSENSUS TASK GAPS blocks each list one entry per bullet starting
# "- "; each entry has a "flagged_by: [slug, slug, ...]" line.
# "Multi-reviewer" = >=2 slugs.
counts="$(awk '
  BEGIN { in_consensus = 0; total = 0; multi = 0 }
  /^=== CONSENSUS FINDINGS ===$/     { in_consensus = 1; next }
  /^=== END CONSENSUS FINDINGS ===$/ { in_consensus = 0; next }
  /^=== CONSENSUS TASK GAPS ===$/    { in_consensus = 1; next }
  /^=== END CONSENSUS TASK GAPS ===$/ { in_consensus = 0; next }
  in_consensus && /^- / { total++ }
  in_consensus && /^[[:space:]]*flagged_by:/ {
    n = gsub(/,/, ",", $0) + 1
    if (index($0, "[]") > 0) { n = 0 }
    if (n >= 2) { multi++ }
  }
  END { printf "%d %d\n", multi, total }
' "${REVIEWER_CONSENSUS_FILE}")"
high_confidence_count="${counts%% *}"
total_consensus_count="${counts##* }"

if [ "${high_confidence_count}" -gt 0 ]; then
  summary="Reviewer consensus flagged ${high_confidence_count} multi-reviewer item(s) across ${total_consensus_count} total consensus item(s)"
else
  summary="Reviewer consensus produced ${total_consensus_count} consensus item(s); none flagged by multiple reviewers"
fi

details="$(head -c 12000 "${REVIEWER_CONSENSUS_FILE}")"

memory_record_candidate \
  --category "patterns" \
  --summary "${summary}" \
  --details "${details}" \
  --workflow "review_autofix" \
  --run-id "${GITHUB_RUN_ID}" \
  --run-attempt "${GITHUB_RUN_ATTEMPT}" \
  --actor "${GITHUB_ACTOR}" \
  --pr-number "${PR_NUMBER}" \
  --source-refs "reviewer_consensus.txt"

true
