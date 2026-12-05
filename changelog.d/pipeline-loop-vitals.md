<!-- changelog: added -->
- **The review sweep now prints one line with the review/CI loop's vital signs every 30 minutes.** It shows at a glance whether work in flight, CI runs and review runs are going down.

Until now, judging whether the pipeline was feeding itself meant counting runs and pull requests by hand. Each tick of `review_autofix_sweep.yml` now ends with a `PIPELINE_LOOP_VITALS` line from `scripts/pipeline_loop_vitals.py`: open `ai/issue-<N>` pull requests against `PIPELINE_WIP_CAP`, issues waiting at `ai:awaiting-approval` and the oldest wait, final CI runs (full and sync-quick) and how many failed, review runs, merged pipeline pull requests, and the run counts per merged pull request. The script only reads. It reuses the runs listing and the pull request snapshot the sweep already has.

| The numbers that matter | Value |
| --- | --- |
| Lines per day | 48 (one per sweep tick) |
| Extra API reads per tick | 3 |
| Window | `PIPELINE_LOOP_VITALS_WINDOW_HOURS`, default 6 hours |
| Switch | `PIPELINE_LOOP_VITALS_ENABLED`, default `true` |
| Baseline, 2026-12-02 over 6.2 hours | 27 in flight, 20 full CI runs, 125 review runs |

What this means for operators: search the "Ensure the final CI run on reviewed PR heads" step log for `PIPELINE_LOOP_VITALS` and compare with the baseline. `in_flight` should stay near `cap`, and `full_ci_per_merged` and `review_runs_per_merged` should fall.

### For contributors

No job or workflow step was added; the call sits at the end of `scripts/review_final_ci_sweep.sh` and its result is ignored, so it cannot fail the sweep. A failed read prints `unknown`. Tests are in `tests/test_review_final_ci.py`.
