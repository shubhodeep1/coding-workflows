#!/usr/bin/env bash
# shellcheck shell=bash
# Body of the "Phase 4d: Review-timeout run inventory" step (id: review-timeout-inventory) of the e2e-smoke-test job in
# .github/workflows/test-and-mark-stable.yml, moved here verbatim (#11167)
# to keep that workflow 50,000+ bytes under the 430,000-byte test ceiling
# (tests/test_test_and_mark_stable_step_scripts_contract.py). The step keeps
# its name, id, if, continue-on-error, timeout-minutes and env in the
# workflow; its run: block checks STABLE_E2E_STEP_SCRIPTS_VERIFIED and sources
# a github.sha-pinned copy of this file from RUNNER_TEMP, so exit/GITHUB_OUTPUT
# act on the step. Issue #9418 / #10105: see the comment above the step.
set -euo pipefail
source scripts/gh_helpers.sh 2>/dev/null || true
case "${TIMEOUT_INV_REASON:-}" in
  review_run_never_started|inactivity) TIMEOUT_INV_REASON_VALUE="${TIMEOUT_INV_REASON}" ;;
  *) TIMEOUT_INV_REASON_VALUE="unknown" ;;
esac
echo "  Review timeout reason: ${TIMEOUT_INV_REASON_VALUE}"
if [ "${TIMEOUT_INV_REASON_VALUE}" = "review_run_never_started" ]; then
  echo "::warning::Phase 4 review run never started before the review timeout (runner queue or concurrency hold; cause unverified, may be environmental)"
fi
if ! [[ "${ISSUE_NUMBER:-}" =~ ^[0-9]+$ ]] \
  || ! [[ "${REVIEW_WORKFLOW_FILE:-}" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*\.yml$ ]] \
  || ! [[ "${TEST_REPO:-}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
  echo "  Skipped review-timeout inventory (missing or invalid inputs)"
  exit 0
fi
timeout_inv_tok() { if [[ "${1:-}" =~ ^[A-Za-z0-9_:.-]+$ ]]; then printf '%s' "$1"; else printf '?'; fi; }
TIMEOUT_INV_BRANCH="ai/issue-${ISSUE_NUMBER}"
TIMEOUT_INV_PR="unknown"
[[ "${PR_NUMBER:-}" =~ ^[0-9]+$ ]] && TIMEOUT_INV_PR="#${PR_NUMBER}"
TIMEOUT_INV_BAIT="none"
[[ "${BAIT_SHA:-}" =~ ^[0-9a-f]{7,40}$ ]] && TIMEOUT_INV_BAIT="${BAIT_SHA:0:7}"
echo "  Review runs on ${TIMEOUT_INV_BRANCH} (PR ${TIMEOUT_INV_PR}, bait=${TIMEOUT_INV_BAIT}):"
if ! TIMEOUT_INV_RUNS="$(_safe_gh_jq "repos/${TEST_REPO}/actions/workflows/${REVIEW_WORKFLOW_FILE}/runs?branch=${TIMEOUT_INV_BRANCH}&per_page=20" \
  --jq '.workflow_runs[]? | "\(.id) \(.event) \(.status) \(.conclusion // "null") \((.head_sha // "")[0:7]) \(.created_at) \(.updated_at)"')"; then
  echo "  (review run inventory fetch failed)"
  exit 0
fi
[ -n "${TIMEOUT_INV_RUNS}" ] || echo "  (no review runs on ${TIMEOUT_INV_BRANCH})"
TIMEOUT_INV_JOB_FETCHES=0
while read -r TIMEOUT_INV_RUN_ID TIMEOUT_INV_RUN_EVENT TIMEOUT_INV_RUN_STATUS TIMEOUT_INV_RUN_CONCL TIMEOUT_INV_RUN_SHA TIMEOUT_INV_RUN_CREATED TIMEOUT_INV_RUN_UPDATED _; do
  [[ "${TIMEOUT_INV_RUN_ID:-}" =~ ^[0-9]+$ ]] || continue
  echo "  run ${TIMEOUT_INV_RUN_ID} event=$(timeout_inv_tok "${TIMEOUT_INV_RUN_EVENT:-}") status=$(timeout_inv_tok "${TIMEOUT_INV_RUN_STATUS:-}") conclusion=$(timeout_inv_tok "${TIMEOUT_INV_RUN_CONCL:-}") head_sha=$(timeout_inv_tok "${TIMEOUT_INV_RUN_SHA:-}") created=$(timeout_inv_tok "${TIMEOUT_INV_RUN_CREATED:-}") updated=$(timeout_inv_tok "${TIMEOUT_INV_RUN_UPDATED:-}")"
  [ "${TIMEOUT_INV_RUN_STATUS:-}" != "completed" ] || continue
  if [ "${TIMEOUT_INV_JOB_FETCHES}" -ge 5 ]; then
    echo "    (job lookup skipped: cap of 5 reached)"
    continue
  fi
  TIMEOUT_INV_JOB_FETCHES=$((TIMEOUT_INV_JOB_FETCHES + 1))
  if ! TIMEOUT_INV_JOBS="$(_safe_gh_jq "repos/${TEST_REPO}/actions/runs/${TIMEOUT_INV_RUN_ID}/jobs?per_page=30" \
    --jq '.jobs[]? | "\(.status) \(.conclusion // "null") \(.created_at // "null") \(.started_at // "null") \(.runner_name // "none" | gsub("[^A-Za-z0-9_.-]"; "_")) \(.name // "" | gsub("[^A-Za-z0-9_.-]"; "_") | .[0:80])"')"; then
    echo "    (job fetch failed for run ${TIMEOUT_INV_RUN_ID})"
    continue
  fi
  if [ -z "${TIMEOUT_INV_JOBS}" ]; then
    echo "    (no jobs yet: run is held before job creation, e.g. a workflow-level concurrency group)"
    continue
  fi
  while read -r TIMEOUT_INV_JOB_STATUS TIMEOUT_INV_JOB_CONCL TIMEOUT_INV_JOB_CREATED TIMEOUT_INV_JOB_STARTED TIMEOUT_INV_JOB_RUNNER TIMEOUT_INV_JOB_NAME _; do
    [ -n "${TIMEOUT_INV_JOB_STATUS:-}" ] || continue
    echo "    job $(timeout_inv_tok "${TIMEOUT_INV_JOB_NAME:-}") status=$(timeout_inv_tok "${TIMEOUT_INV_JOB_STATUS}") conclusion=$(timeout_inv_tok "${TIMEOUT_INV_JOB_CONCL:-}") created=$(timeout_inv_tok "${TIMEOUT_INV_JOB_CREATED:-}") started=$(timeout_inv_tok "${TIMEOUT_INV_JOB_STARTED:-}") runner=$(timeout_inv_tok "${TIMEOUT_INV_JOB_RUNNER:-}")"
  done <<< "${TIMEOUT_INV_JOBS}"
done <<< "${TIMEOUT_INV_RUNS}"
echo "  hint: job status=queued with runner=none -> no runner (starvation); run with no jobs -> concurrency hold"
