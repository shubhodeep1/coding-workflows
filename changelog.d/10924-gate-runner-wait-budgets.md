<!-- changelog: fixed -->
- **The release gate no longer fails only because its watched runs waited for hosted runners.** Refs #10924, Refs #10910.

  - `test-and-mark-stable.yml`, job `e2e-smoke-test`: time the clarify, plan, implement, review and orchestrate-poll runs spend queued for a runner no longer counts against their phase budgets.
    - Phase 4 (review) moves its wall-clock deadline out by the measured runner wait, at most `E2E_REVIEW_MAX_RUNNER_WAIT_MINUTES` (default 120) and never past the existing ceiling.
    - A completed review run whose bait-coverage log read failed (`logs_unavailable`) is read again within the ceiling instead of ending the phase.
    - The other phases treat a confirmed runner wait as activity, up to `E2E_<PHASE>_MAX_RUNNER_WAIT_MINUTES` (default 60). Past a job ceiling the extension stops and the phase's normal inactivity limit applies, so no phase ends earlier than before.
    - Phase 6 (orchestrate-poll) stays non-blocking: at its cap it times out with a warning, as on a stall.
  - At a cap in Phases 1-4, the phase ends with an error that names the runner wait and passes. A new step named `RUNNER_WAIT_ONLY: e2e <phase> run got no runner` then fails the job. The gate's runner-wait stop does not count such a job as a real failure, so the gate cancels itself and the poller's same-day retry runs.
  - Job `e2e-alt-model-test` gets the same rule. Its deadline moves while this issue's runs wait for runners, up to `ALT_MODEL_MAX_RUNNER_WAIT_SECS` (default 5400), and its `timeout-minutes` goes from 139 to 230.
  - New log lines: `E2E_RUNNER_WAIT` and `ALT_MODEL_WAIT`.
  - Promote cycle (`promote-main-to-stable.yml`, job `cycle`): `PROMOTE_CYCLE_GATE_WAIT_SECS` now defaults to `20700` (was `18000`), and the job's `timeout-minutes` goes from 340 to 360.
    - The new `PROMOTE_CYCLE_GATE_WAIT_HORIZON_SECS` (default `20700`) caps the wait at script start + that value.
    - When the wait runs out with the gate still running, no real failure in its jobs and evidence of a runner wait (a job queued without a runner, a job failed only by `RUNNER_WAIT_ONLY:` steps, or a job still waiting on a watched run while runs queued since the gate started have waited at least `PROMOTE_CYCLE_GATE_REPO_QUEUED_MIN_AGE_SECS`, default 300 s, in the repository), the cycle cancels the gate. It then skips as `smoke_gate_cancelled cause=runner_wait`, so the same-day retry runs. Otherwise it fails as `smoke_gate_timeout`, as before.
    - New log line: `PROMOTE_CYCLE_GATE_WAIT_EXPIRED`.

What this means for consumer repos: nothing changes. This affects only this repository's release gate and promote cycle.
