<!-- agents: section="Workflow architecture" -->
- Release-gate wait deadlines (#11080): "Validate prerequisites" in the
  `e2e-smoke-test` job of `test-and-mark-stable.yml` turns the serial budget
  it already checks into three end times. It writes `E2E_CLARIFY_DEADLINE_EPOCH`,
  `E2E_PLAN_DEADLINE_EPOCH` and `E2E_IMPLEMENT_DEADLINE_EPOCH` to `GITHUB_ENV`
  (implement = start + job timeout - review/editor-retry/Phase 6/Phase 7/reserve
  budgets; plan = implement - (phase + pre-push gate extra); clarify = plan -
  plan timeout; defaults 90/150/185 minutes). The Phase 1 body, and
  `scripts/stable_e2e_step_wait_plan.sh` and
  `scripts/stable_e2e_step_wait_implement.sh`, check their value after each
  poll's success exit. On the deadline they fail with `status=timeout` plus
  `deadline_reached=true`. A missing or non-numeric value turns the check off.
  Phase 4 keeps its own `REVIEW_PHASE_DEADLINE_CEILING`, which comes later.
  Phase 2's "other active Plan run(s)" branch applies the inactivity limit
  through `fail_plan_active_wait_if_idle`. A change in the active run's id or
  status counts as activity. Before that check it probes the active run
  itself for a #10924 runner wait (`e2e_runner_wait_probe`), so a run that
  gets no runner ends on the runner-wait cap (`runner_wait=true`).

<!-- agents: section="Stable log prefixes (contractual)" -->
- `E2E_PHASE_DEADLINE` release-gate wait deadline (#11080, the Phase 1 body in `test-and-mark-stable.yml`, `scripts/stable_e2e_step_wait_plan.sh`, `scripts/stable_e2e_step_wait_implement.sh`): `E2E_PHASE_DEADLINE phase=<clarify|plan|implement> outcome=armed deadline=<epoch> remaining_seconds=<n>` once before the wait loop when the step's `E2E_*_DEADLINE_EPOCH` is a positive integer, and `E2E_PHASE_DEADLINE phase=<...> outcome=reached waited_seconds=<n> deadline=<epoch> run=<id|unknown>` when the wait stops at it (`status=timeout`, `deadline_reached=true`).
LOG_PREFIX.name=E2E_PHASE_DEADLINE
- `E2E_PLAN_WAIT_ACTIVE_RUN` Phase 2 active Plan run (#11080, `scripts/stable_e2e_step_wait_plan.sh`): `E2E_PLAN_WAIT_ACTIVE_RUN run=<id> status=<queued|in_progress> created_at=<ts|unknown> run_started_at=<ts|unknown>`, printed in the "other active Plan run(s)" branch each time the newest active Plan run for the issue changes id or status. That change also resets the inactivity timer. Read from the runs page the branch already fetched.
LOG_PREFIX.name=E2E_PLAN_WAIT_ACTIVE_RUN
