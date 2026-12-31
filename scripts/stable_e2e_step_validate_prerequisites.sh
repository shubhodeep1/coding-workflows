#!/usr/bin/env bash
# shellcheck shell=bash
# Body of the "Validate prerequisites" step (no id) of the e2e-smoke-test job in
# .github/workflows/test-and-mark-stable.yml, moved here verbatim (#11167)
# to keep that workflow 50,000+ bytes under the 430,000-byte test ceiling
# (tests/test_test_and_mark_stable_step_scripts_contract.py). The step keeps
# its name, id, if and env in the workflow; its run: block checks
# STABLE_E2E_STEP_SCRIPTS_VERIFIED and sources a github.sha-pinned copy
# of this file from RUNNER_TEMP, so exit/GITHUB_OUTPUT act on the step.
declare -F gh_api_retry >/dev/null || source scripts/gh_helpers.sh  # #10225: rate-limit-aware reads
set -euo pipefail
# Phase 4 (#8004) and Phase 4b cap their deadline extensions
# against the job's start, so the serial budget below still holds.
# Kept in a local too: GITHUB_ENV is not visible in this step (#11080).
E2E_JOB_STARTED_LOCAL_EPOCH=$(date +%s)
echo "E2E_JOB_STARTED_EPOCH=${E2E_JOB_STARTED_LOCAL_EPOCH}" >> "$GITHUB_ENV"
if [ -z "${GH_TOKEN}" ]; then
  echo "::error::GH_PAT secret is required for E2E tests (GITHUB_TOKEN cannot trigger downstream workflows)"
  exit 1
fi
if ! [[ "${TEST_REPO}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
  echo "::error::test_repo must match owner/repo."
  exit 1
fi
for timeout_value in \
  "${PHASE_TIMEOUT}" \
  "${PLAN_PHASE_TIMEOUT}" \
  "${REVIEW_TIMEOUT}" \
  "${REVIEW_STEP_TIMEOUT}" \
  "${E2E_JOB_TIMEOUT_MINUTES}" \
  "${REVIEW_PHASE_HANDOFF_BUDGET_MINUTES}" \
  "${EDITOR_RETRY_BUDGET_MINUTES}" \
  "${PHASE7_WAIT_BUDGET_MINUTES}" \
  "${PHASE7_QUEUE_WAIT_CAP_MINUTES}" \
  "${E2E_FINALIZATION_RESERVE_MINUTES}" \
  "${PREPUSH_GATE_STEP_STALL_MINUTES}"; do
  if ! [[ "${timeout_value}" =~ ^[0-9]+$ ]] || [ "${timeout_value}" -lt 1 ]; then
    echo "::error::E2E timeout budgets must be positive integers."
    exit 1
  fi
done
# Extra time Phase 3b may wait on the pre-push gate step (#8244).
PREPUSH_GATE_EXTRA_BUDGET_MINUTES=$((PREPUSH_GATE_STEP_STALL_MINUTES - PHASE_TIMEOUT))
if [ "${PREPUSH_GATE_EXTRA_BUDGET_MINUTES}" -lt 0 ]; then
  PREPUSH_GATE_EXTRA_BUDGET_MINUTES=0
fi
REVIEW_EFFECTIVE_BUDGET_MINUTES="${REVIEW_STEP_TIMEOUT}"
if [ "${REVIEW_EFFECTIVE_BUDGET_MINUTES}" -gt 90 ]; then
  REVIEW_EFFECTIVE_BUDGET_MINUTES=90
fi
REVIEW_EFFECTIVE_BUDGET_MINUTES=$((REVIEW_EFFECTIVE_BUDGET_MINUTES + REVIEW_PHASE_HANDOFF_BUDGET_MINUTES))
if [ "${REVIEW_TIMEOUT}" -gt "${REVIEW_EFFECTIVE_BUDGET_MINUTES}" ]; then
  REVIEW_EFFECTIVE_BUDGET_MINUTES="${REVIEW_TIMEOUT}"
fi
E2E_SERIAL_BUDGET_MINUTES=$((
  (2 * PHASE_TIMEOUT) +
  PLAN_PHASE_TIMEOUT +
  REVIEW_EFFECTIVE_BUDGET_MINUTES +
  EDITOR_RETRY_BUDGET_MINUTES +
  PHASE_TIMEOUT +
  PHASE7_WAIT_BUDGET_MINUTES +
  E2E_FINALIZATION_RESERVE_MINUTES +
  PREPUSH_GATE_EXTRA_BUDGET_MINUTES
))
echo "E2E conservative serial budget: ${E2E_SERIAL_BUDGET_MINUTES}/${E2E_JOB_TIMEOUT_MINUTES} minutes"
if [ "${E2E_SERIAL_BUDGET_MINUTES}" -gt "${E2E_JOB_TIMEOUT_MINUTES}" ]; then
  echo "::error::Configured E2E phase budgets require ${E2E_SERIAL_BUDGET_MINUTES}m, exceeding the ${E2E_JOB_TIMEOUT_MINUTES}m job timeout."
  echo "::error::Budget = 2*phase(${PHASE_TIMEOUT}) + plan(${PLAN_PHASE_TIMEOUT}) + max(review=${REVIEW_TIMEOUT}, min(review-step=${REVIEW_STEP_TIMEOUT}, cap=90) + handoff=${REVIEW_PHASE_HANDOFF_BUDGET_MINUTES}) + editor-retry(${EDITOR_RETRY_BUDGET_MINUTES}) + phase-6(${PHASE_TIMEOUT}) + phase-7(${PHASE7_WAIT_BUDGET_MINUTES}) + finalization(${E2E_FINALIZATION_RESERVE_MINUTES}) + prepush-gate-extra(${PREPUSH_GATE_EXTRA_BUDGET_MINUTES})."
  exit 1
fi
# BEGIN e2e wait deadlines (#11080)
# Latest end time of the Phase 1, 2 and 3b waits: each leaves the
# serial budget of every later phase plus the finalization reserve,
# so a slow wait fails by name instead of the job hitting
# timeout-minutes. The check above keeps every value positive.
E2E_IMPLEMENT_WAIT_BUDGET_MINUTES=$((PHASE_TIMEOUT + PREPUSH_GATE_EXTRA_BUDGET_MINUTES))
E2E_AFTER_IMPLEMENT_BUDGET_MINUTES=$((REVIEW_EFFECTIVE_BUDGET_MINUTES + EDITOR_RETRY_BUDGET_MINUTES + PHASE_TIMEOUT + PHASE7_WAIT_BUDGET_MINUTES + E2E_FINALIZATION_RESERVE_MINUTES))
E2E_IMPLEMENT_DEADLINE_MINUTES=$((E2E_JOB_TIMEOUT_MINUTES - E2E_AFTER_IMPLEMENT_BUDGET_MINUTES))
E2E_PLAN_DEADLINE_MINUTES=$((E2E_IMPLEMENT_DEADLINE_MINUTES - E2E_IMPLEMENT_WAIT_BUDGET_MINUTES))
E2E_CLARIFY_DEADLINE_MINUTES=$((E2E_PLAN_DEADLINE_MINUTES - PLAN_PHASE_TIMEOUT))
{
  echo "E2E_CLARIFY_DEADLINE_EPOCH=$((E2E_JOB_STARTED_LOCAL_EPOCH + E2E_CLARIFY_DEADLINE_MINUTES * 60))"
  echo "E2E_PLAN_DEADLINE_EPOCH=$((E2E_JOB_STARTED_LOCAL_EPOCH + E2E_PLAN_DEADLINE_MINUTES * 60))"
  echo "E2E_IMPLEMENT_DEADLINE_EPOCH=$((E2E_JOB_STARTED_LOCAL_EPOCH + E2E_IMPLEMENT_DEADLINE_MINUTES * 60))"
} >> "$GITHUB_ENV"
echo "E2E phase deadlines (minutes after start): clarify=${E2E_CLARIFY_DEADLINE_MINUTES} plan=${E2E_PLAN_DEADLINE_MINUTES} implement=${E2E_IMPLEMENT_DEADLINE_MINUTES}"
# END e2e wait deadlines (#11080)
# Issue #10924: job time each runner-wait extension must leave for
# its own phase and every later one (e2e_runner_wait_init).
{
  echo "E2E_RESERVE_FROM_CLARIFY_MINUTES=${E2E_SERIAL_BUDGET_MINUTES}"
  echo "E2E_RESERVE_FROM_PLAN_MINUTES=$(( E2E_SERIAL_BUDGET_MINUTES - PHASE_TIMEOUT ))"
  echo "E2E_RESERVE_FROM_IMPLEMENT_MINUTES=$(( E2E_SERIAL_BUDGET_MINUTES - PHASE_TIMEOUT - PLAN_PHASE_TIMEOUT ))"
  echo "E2E_RESERVE_FROM_ORCHESTRATE_MINUTES=$(( PHASE_TIMEOUT + PHASE7_WAIT_BUDGET_MINUTES + E2E_FINALIZATION_RESERVE_MINUTES ))"
} >> "${GITHUB_ENV:-/dev/null}"
echo "Target repo: ${TEST_REPO}"
echo "Phase timeout: ${PHASE_TIMEOUT} minutes"
echo "Review workflow file: ${REVIEW_WORKFLOW_FILE}"
# Validate REVIEW_WORKFLOW_FILE before it gets passed to
# `gh workflow run` / Actions API as a positional. If the
# value starts with `-` (e.g. `--help`), gh would treat it
# as a flag; if it contains `/` or other unexpected chars,
# the API path can break. Require a leading alphanumeric
# character so degenerate basenames like `.yml`, `..yml`,
# `-x.yml` are rejected at validation time instead of
# later at dispatch.
#
# Use bash's `[[ =~ ]]` rather than `printf | grep -qE` so
# the match anchors against the WHOLE variable value
# (including any embedded newlines), not just the first
# line. The hyphen sits at the end of the character class
# so it's literal under POSIX ERE.
if ! [[ "${REVIEW_WORKFLOW_FILE}" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*\.yml$ ]]; then
  echo "::error::REVIEW_WORKFLOW_FILE='${REVIEW_WORKFLOW_FILE}' is not a safe basename matching ^[A-Za-z0-9][A-Za-z0-9_.-]*\\.yml\$ — refusing to proceed"
  exit 1
fi
# Verify we can access the repo
gh_api_retry "repos/${TEST_REPO}" --jq '.full_name' \
  || { echo "::error::Cannot access ${TEST_REPO}. Check GH_PAT permissions."; exit 1; }
