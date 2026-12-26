<!-- agents: section="Workflow file size limit" -->
- `test-and-mark-stable.yml` step script outside the e2e job (#11600): the
  budget watch reported the workflow over the 50,000-byte headroom mark, so
  the body of the `clarify-rejects-unsolvable-test` job's "Wait for clarify
  to flag for clarification" step (`id: wait`) moved verbatim to
  `scripts/stable_e2e_step_clarify_rejects_wait.sh` (the file is now 376,248
  bytes). It is the first `stable_e2e_step_*.sh` move outside
  `e2e-smoke-test`: that job got its own "Checkout release-gate step
  scripts" / "Verify release-gate step scripts" pair (pinned to
  `github.sha`, listing only that job's scripts, placed before "Create
  unsolvable issue" so a failed verify leaks no test issue) and the same
  fail-closed `STABLE_E2E_STEP_SCRIPT` wrapper. Scripts of jobs other than
  `e2e-smoke-test` go in `TEST_AND_MARK_STABLE_JOB_STEP_SCRIPTS` (step name
  -> `(job id, script)`) in `tests/review_autofix_step_scripts.py`, not in
  `TEST_AND_MARK_STABLE_STEP_SCRIPTS`;
  `test_job_step_scripts_are_wrapped_pinned_and_verified` pins the pair and
  the wrapper per job. Tests that run the body read
  `expanded_test_and_mark_stable_text()`. No new log prefix.
