<!-- agents: section="Workflow architecture" -->
Loop vital signs: at the end of each review sweep tick (`review_autofix_sweep.yml`, every 30 minutes, step "Ensure the final CI run on reviewed PR heads"), `scripts/review_final_ci_sweep.sh` runs `scripts/pipeline_loop_vitals.py` right before its `REVIEW_FINAL_CI_SWEEP_BASE_SYNC outcome=done` line. The script prints one line and changes nothing:

`PIPELINE_LOOP_VITALS window_minutes=<n> in_flight=<n> cap=<n> waiting=<n|unknown> oldest_wait_minutes=<n|na|unknown> full_ci_runs=<n> quick_ci_runs=<n> final_ci_failed=<n> review_runs=<n|n+|unknown> merged=<n|unknown> full_ci_per_merged=<x.y|na|unknown> review_runs_per_merged=<x.y|x.y+|na|unknown>`

- `in_flight` / `cap`: open non-draft pull requests whose head is `ai/issue-<N>` in this repository, against `PIPELINE_WIP_CAP` (read as `pipeline_wip_cap_value` reads it; `0` = off).
- `waiting` / `oldest_wait_minutes`: open issues labelled `ai:awaiting-approval`, and the minutes since the least recently updated one changed (`na` with none).
- `full_ci_runs` / `quick_ci_runs` / `final_ci_failed`: `workflow_dispatch` runs of `ci.yml` titled `CI [pr:<n>]` created in the window, those with the ` [sync-quick]` suffix, and the ones of either kind that finished with `failure`.
- `review_runs`: runs of `internal-review.yml` created in the window; `100+` (and a `+` on its ratio) when the newest 100 runs all fall inside the window, so the count is a lower bound. `merged`: pull requests with an `ai/issue-<N>` head merged in the window. The two `*_per_merged` values divide the run counts by `merged` (`na` when nothing merged).
- `window_minutes`: `PIPELINE_LOOP_VITALS_WINDOW_HOURS` (default 6, 1-48), or less when the newest 100 `ci.yml` runs do not reach back that far.

Baseline to compare with (2026-12-02, 6.2 hours, before the work-in-progress cap): 27 in flight, 20 full CI runs, 125 review runs.

API cost: the `ci.yml` runs listing and the PR snapshot are the sweep's own (no call). Three reads per tick are added: `issues?state=open&labels=ai:awaiting-approval`, `actions/workflows/internal-review.yml/runs?per_page=100`, and `pulls?state=closed&sort=updated&direction=desc&per_page=100`. A failed read prints `unknown` for its fields. The call has a 120-second limit and its result is ignored, so it cannot fail the step. A tick that returns before the base-sync pass (no snapshot, listing failed) prints no line. Switch: `PIPELINE_LOOP_VITALS_ENABLED` (default `true`).

Tests: `tests/test_review_final_ci.py` (`test_vitals_*`, `test_sweep_prints_the_vitals_line_after_the_base_sync_pass`).

<!-- agents: section="Stable log prefixes (contractual)" -->
- `PIPELINE_LOOP_VITALS` (`scripts/pipeline_loop_vitals.py`, run by `scripts/review_final_ci_sweep.sh`; fixed keys in this order: `window_minutes=`, `in_flight=`, `cap=`, `waiting=`, `oldest_wait_minutes=`, `full_ci_runs=`, `quick_ci_runs=`, `final_ci_failed=`, `review_runs=`, `merged=`, `full_ci_per_merged=`, `review_runs_per_merged=`; values are integers, one-decimal ratios, `na` or `unknown`; `review_runs` and its ratio end in `+` when the count is a lower bound)
LOG_PREFIX.name=PIPELINE_LOOP_VITALS
