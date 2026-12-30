#!/usr/bin/env bash
# shellcheck shell=bash
# Body of the "Phase 5: Orchestrator script integration test" step (id: orchestrator-scripts) of the e2e-smoke-test job in
# .github/workflows/test-and-mark-stable.yml, moved here verbatim (#11167)
# to keep that workflow 50,000+ bytes under the 430,000-byte test ceiling
# (tests/test_test_and_mark_stable_step_scripts_contract.py). The step keeps
# its name, id, if and env in the workflow; its run: block checks
# STABLE_E2E_STEP_SCRIPTS_VERIFIED and sources a github.sha-pinned copy
# of this file from RUNNER_TEMP, so exit/GITHUB_OUTPUT act on the step.
set -euo pipefail
echo "Running orchestrator script integration tests..."

# 5a: Python unit tests
echo "── Unit tests ──"
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_orchestrate_lib.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_blocker_check.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_codex_stall_guard_poller.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_orchestrate_force_tick.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_orchestrator_concurrency_caps.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_orchestrate_integration_ahead_by_gate.py

# 5b: CLI integration — validate a synthetic decomposition
echo ""
echo "── CLI: validate decomposition ──"
SYNTH_FILE="$(mktemp --suffix=.json)"
cat > "${SYNTH_FILE}" <<'SYNTH'
{
  "schema_version": "orchestrate_decomposition.v1",
  "project_title": "E2E Orchestrator Validation",
  "project_summary": "Synthetic project for integration testing",
  "issues": [
    {"id": "setup", "title": "Setup", "body": "Setup task", "priority": 1},
    {"id": "impl", "title": "Implement", "body": "Implementation", "priority": 2},
    {"id": "test", "title": "Test", "body": "Testing", "priority": 3}
  ],
  "dependency_edges": [
    {"from": "setup", "to": "impl"},
    {"from": "impl", "to": "test"}
  ]
}
SYNTH
python3 scripts/orchestrate_lib.py validate --input-file "${SYNTH_FILE}"

echo ""
echo "── CLI: compute waves ──"
WAVE_OUTPUT="$(python3 scripts/orchestrate_lib.py compute-waves --input-file "${SYNTH_FILE}")"
WAVE_COUNT="$(echo "${WAVE_OUTPUT}" | jq '.total_waves')"
echo "Waves: ${WAVE_COUNT}"
if [ "${WAVE_COUNT}" -ne 3 ]; then
  echo "::error::Expected 3 waves for linear dependency chain, got ${WAVE_COUNT}"
  exit 1
fi

# 5c: CLI integration — check-wave-status with review-blocked labels
echo ""
echo "── CLI: check-wave-status with review-blocked ──"
STATE_FILE="$(mktemp --suffix=.json)"
cat > "${STATE_FILE}" <<'STATE'
{
  "schema_version": "orchestrate_state.v1",
  "project_title": "Test",
  "total_issues": 2,
  "total_waves": 1,
  "current_wave": 1,
  "judge_cycle": 0,
  "recovery_attempted": false,
  "review_blocked_retries": {},
  "status": "in_progress",
  "waves": [{"wave": 1, "issues": [
    {"id": "a", "github_issue": 100, "status": "pending"},
    {"id": "b", "github_issue": 101, "status": "pending"}
  ]}],
  "dependency_edges": [],
  "issue_number_map": {},
  "pending_issue_defs": {}
}
STATE
LABELS_JSON='{"100": ["ai:review-blocked"], "101": ["ai:merged"]}'
STATUS_OUTPUT="$(python3 scripts/orchestrate_lib.py check-wave-status \
  --state-file "${STATE_FILE}" \
  --labels-json "${LABELS_JSON}")"
echo "${STATUS_OUTPUT}" | jq '.'

RB_FLAG="$(echo "${STATUS_OUTPUT}" | jq '.any_review_blocked')"
if [ "${RB_FLAG}" != "true" ]; then
  echo "::error::Expected any_review_blocked=true, got ${RB_FLAG}"
  exit 1
fi
WAVE_DONE="$(echo "${STATUS_OUTPUT}" | jq '.wave_complete')"
if [ "${WAVE_DONE}" != "false" ]; then
  echo "::error::Expected wave_complete=false (review-blocked issue), got ${WAVE_DONE}"
  exit 1
fi

# 5d: Validate prompt files exist and are non-empty
echo ""
echo "── Prompt files validation ──"
for pf in prompts/mode-judge.txt prompts/mode-judge-review-blocked.txt prompts/mode-judge-stall-recovery.txt; do
  if [ ! -s "${pf}" ]; then
    echo "::error::Prompt file ${pf} is missing or empty"
    exit 1
  fi
  echo "OK: ${pf} ($(wc -c < "${pf}") bytes)"
done

# 5e: Shell script syntax
echo ""
echo "── Shell script syntax ──"
bash -n scripts/orchestrate_poll_process.sh
echo "OK: orchestrate_poll_process.sh"
bash -n scripts/pr_checks_lib.sh
echo "OK: pr_checks_lib.sh"

# 5f: Label contract validation
echo ""
echo "── Label contract ──"
python3 scripts/ai_labels.py contract-validate \
  --contract-file .github/ai/label_contract.v1.json

# 5g: Judge integration-ref context regression guard
echo ""
echo "── Judge integration-ref context regression guard ──"
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_orchestrate_poll_process.py test_wave_judge_uses_integration_branch_context_when_available
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_orchestrate_poll_process.py test_wave_judge_uses_default_branch_context_without_integration_metadata

echo ""
echo "✓ All orchestrator script integration tests passed"
echo "status=success" >> "$GITHUB_OUTPUT"

rm -f "${SYNTH_FILE}" "${STATE_FILE}"
