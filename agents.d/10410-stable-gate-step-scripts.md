<!-- agents: section="Workflow file size limit" -->
- Release gate Phase 3b and 6 (#10410): `test-and-mark-stable.yml` reached
  429,650 bytes, so two more `e2e-smoke-test` step bodies moved out:
  "Phase 3b: Wait for PR creation (implement phase)" to
  `scripts/stable_e2e_step_wait_implement.sh` and "Phase 6: Simulate
  review-blocked and verify poller handles it" to
  `scripts/stable_e2e_step_review_blocked_sim.sh`, next to "Phase 3c: Inject
  editor bait commit on PR branch", which #10344 had already moved to
  `scripts/stable_e2e_step_inject_bait.sh`. They use the same
  `github.sha`-pinned sparse checkout, the same "Verify release-gate step
  scripts" loop, the same fail-closed wrapper and a
  `TEST_AND_MARK_STABLE_STEP_SCRIPTS` entry like Phase 4. Tests that read
  those bodies use `expanded_test_and_mark_stable_text()`. In each script
  `set -euo pipefail` comes first and `scripts/gh_helpers.sh` is sourced right
  after it, as in `scripts/stable_e2e_step_deep_verify.sh`.
