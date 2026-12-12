#!/usr/bin/env bash
# shellcheck shell=bash
# Body of the "Phase 0a: Hot orchestrate-poll regression guard" step (id: hot-poller-guard) of the e2e-smoke-test job in
# .github/workflows/test-and-mark-stable.yml, moved here verbatim (#11167)
# to keep that workflow 50,000+ bytes under the 430,000-byte test ceiling
# (tests/test_test_and_mark_stable_step_scripts_contract.py). The step keeps
# its name, id, if and env in the workflow; its run: block checks
# STABLE_E2E_STEP_SCRIPTS_VERIFIED and sources a github.sha-pinned copy
# of this file from RUNNER_TEMP, so exit/GITHUB_OUTPUT act on the step.
set -euo pipefail
# The guard's test module imports pytest, and nothing earlier in
# this job installs it (run 37624152181 failed with
# ModuleNotFoundError: No module named 'pytest'). Install and
# verify it here, failing closed, with the same pip + apt
# sequence Phase 4b uses.
PYTEST_INSTALL_LOG="${RUNNER_TEMP:-/tmp}/hot_poller_pytest_install.log"
: > "${PYTEST_INSTALL_LOG}"
python3 -m pip install --quiet pytest >>"${PYTEST_INSTALL_LOG}" 2>&1 || {
  echo "::warning::pip install pytest failed; trying apt fallback"
  sudo apt-get update -qq >>"${PYTEST_INSTALL_LOG}" 2>&1 || true
  sudo apt-get install -y --no-install-recommends python3-pytest >>"${PYTEST_INSTALL_LOG}" 2>&1 || true
}
if ! python3 -c "import pytest" 2>/dev/null; then
  echo "::error::pytest is not importable after pip + apt install attempts; cannot run hot orchestrate-poll guard"
  echo "::group::pytest install diagnostics"
  cat "${PYTEST_INSTALL_LOG}" || true
  echo "::endgroup::"
  echo "status=pytest_unavailable" >> "$GITHUB_OUTPUT"
  exit 1
fi
echo "Running hot orchestrate-poll regression guard..."
if PYTHONDONTWRITEBYTECODE=1 python3 tests/test_orchestrate_poll_process.py test_implementation_failed_reissue_preserves_dependency_gates_and_pending_defs; then
  echo "status=success" >> "$GITHUB_OUTPUT"
else
  HOT_POLLER_RC=$?
  echo "status=exit_code=${HOT_POLLER_RC}" >> "$GITHUB_OUTPUT"
  exit "${HOT_POLLER_RC}"
fi
