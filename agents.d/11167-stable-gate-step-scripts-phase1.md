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
  smoke issues and PRs. Phase 4d also stays inline, because it sits outside the
  #9418 heal scope.
