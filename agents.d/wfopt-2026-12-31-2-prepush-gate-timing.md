<!-- agents: section="Pre-push affected-test gate" -->
**Final-line timing keys (wfopt-2026-12-31-2).** The final gate line of `scripts/review_autofix_step_prepush_test_gate.sh` (`PREPUSH_TEST_GATE phase=review|resolver|heal outcome=... initial=...`) and of `scripts/implement_step_prepush_test_gate.sh` (`PREPUSH_TEST_GATE phase=implement outcome=... initial=...`) ends, after `not_run=`, with five integer keys in this order:
- `elapsed_secs`: seconds since the gate step started (`rpg_started` / `gate_started`).
- `run1_secs`: the first gate run.
- `repair_secs`: the repair call; with `PERSIST_REPAIR_LOOP_ENABLED=true`, the sum of every repair turn.
- `run2_secs`: the re-run after a repair; with the repair loop on, the sum of every re-run.
- `timeout_secs`: the per-run timeout actually used, in seconds, after the `PREPUSH_TEST_GATE_TIMEOUT_MINUTES` clamp and the step-budget fit (`timeout_clamped=`). When not even a 1-minute run fits (implement), the timeout is not lowered and this shows the configured value.

A part that did not run prints 0. All values come from `SECONDS` deltas (no new process, no new env var). The keys are appended only; every existing key, including review's ` reason=` suffix, keeps its position, and readers match on `outcome=`. The integration-sync gate line, the done-check path and the other `outcome=` lines (`repair_skipped`, `warning`, `final_ci_named`) are unchanged.
