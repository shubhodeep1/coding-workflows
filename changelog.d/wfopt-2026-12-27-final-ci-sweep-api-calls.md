<!-- changelog: changed -->
- **The final-CI sweep's two summary lines now say how many GitHub calls each pass made.** Sweep run 52108951525 spent 104 of its 136 GitHub calls in the final-CI step and dispatched nothing, and the logs did not show which pass made them. `REVIEW_FINAL_CI_SWEEP outcome=done ...` and `REVIEW_FINAL_CI_SWEEP_BASE_SYNC outcome=done ...` (`scripts/review_final_ci_sweep.sh`) now end with `api_calls=<n>`: the gh calls that pass made, counted from the gh call counter log the job already writes. It reads `unknown` when the counter is off, its log cannot be read, or the count went backwards. All earlier fields are unchanged. The sweep makes no new API calls and there is nothing to configure.

Refs #12505
