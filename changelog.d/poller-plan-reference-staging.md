<!-- changelog: fixed -->
- **The plan drift watch works in consumer repositories.** Refs #12165, #10944, #10461.

  - The poller's "Stage workflow support files" step in `orchestrate_poll.yml` now stages `scripts/orchestrate_plan_reference.py` from the pinned support commit (falling back to main), so `_plan_drift_build_blob_query` builds its query in consumer repositories instead of logging `PLAN_DRIFT outcome=read_failed reason=query_build`.
  - When neither support commit has the helper, the step prints a notice and removes any checkout copy, so a consumer's own file is never imported into the poller job.
  - `tests/test_orchestrate_poll_workflow_contract.py` now fails when a repository module imported by the poller's inline Python is not staged.
