<!-- changelog: fixed -->
- **The poller test harness no longer inherits a scheduled CI run's idle-tick inputs.**

`_run_poller` in `tests/test_orchestrate_poll_process.py` copied the CI runner's environment, so on a scheduled CI run the poller saw `GITHUB_EVENT_NAME=schedule`. That turned on the idle-tick backoff in `gh_poll_optional_step_gate`, which skipped the sweep-only unblock scan on odd 15-minute ticks, and `test_unblock_scan_sweep_only_mode_runs_without_tracking_work` failed depending on the clock (CI run 50276914214, follow-up to #11493). The harness now drops `GITHUB_EVENT_NAME`, `POLL_IDLE_TICK` and `POLL_IDLE_SWEEP_EVERY_N_TICKS` before it starts the poller; a test can still opt in through `env_overrides`. The new regression test `test_run_poller_isolates_scheduled_runner_idle_tick` covers both the isolation and the opted-in scheduled skip.

The regression test was run both ways with the module's own runner (`python3 tests/test_orchestrate_poll_process.py <test>`). With the `_run_poller` change removed, as on the reported head `33492ccf`, it failed: the poller printed `POLL_IDLE_SWEEP outcome=skip tick=1 every=2 step=unblock_scan` and no `UNBLOCK_SCAN` line. With the fix, it passed, and so did `test_unblock_scan_sweep_only_mode_runs_without_tracking_work`.

What this means for operators: nothing changes in production. The idle-tick gate and its defaults are unchanged.
