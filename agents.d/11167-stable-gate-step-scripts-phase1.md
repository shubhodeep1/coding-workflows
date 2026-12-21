<!-- agents: section="Workflow file size limit" -->
- Release gate prerequisites, Phase 0a, create-issue, Phase 1 and Phase 5
  (#11167): `test-and-mark-stable.yml` reached 408,611 bytes, so five more
  `e2e-smoke-test` step bodies moved out verbatim: "Validate prerequisites" to
  `scripts/stable_e2e_step_validate_prerequisites.sh`, "Phase 0a: Hot
  orchestrate-poll regression guard" to
  `scripts/stable_e2e_step_hot_poller_guard.sh`, "Create E2E test issue" to
  `scripts/stable_e2e_step_create_issue.sh`, "Phase 1: Wait for clarify to
  complete" to `scripts/stable_e2e_step_wait_clarify.sh` and "Phase 5:
  Orchestrator script integration test" to
  `scripts/stable_e2e_step_orchestrator_scripts.sh`. They use the same
  `github.sha`-pinned sparse checkout, "Verify release-gate step scripts" loop,
  fail-closed wrapper and `TEST_AND_MARK_STABLE_STEP_SCRIPTS` entry as the
  earlier moves. Phase 1's one `steps.create-issue.outputs.created_after`
  expression now comes from the step's `CLARIFY_WAIT_CREATED_AFTER` env and is
  read as `"${CLARIFY_WAIT_CREATED_AFTER:-}"`. Tests that read these bodies use
  `expanded_test_and_mark_stable_text()`. The `always()` steps "Verify all
  phases passed" and "Cleanup test artifacts" stay inline: they also run after
  the step-script verify failed, and a wrapped body would then stop and leak
  smoke issues and PRs. After the merges from `main` grew the file to 385,307
  bytes, "Phase 4d: Review-timeout run inventory" moved to
  `scripts/stable_e2e_step_review_timeout_inventory.sh` the same way, and the
  deep-verify step's #11078 `DEEP_VERIFY_FAILED` tail moved to the end of
  `scripts/stable_e2e_step_deep_verify.sh` (sourced in the same shell, so it
  still runs after the summary and may only print), leaving 379,519 bytes.
