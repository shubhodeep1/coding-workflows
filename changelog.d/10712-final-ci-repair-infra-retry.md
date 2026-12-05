<!-- changelog: fixed -->
- **A final-CI repair round that lost its runner is now retried.** Refs #10702, #10660, #10711 (issue #10712).

  - The review sweep skips a reviewed PR whose final CI failed, because the failed run sends the PR back to review once. If that review run died because its runner was lost or shut down, the PR used to sit until someone noticed.
  - The sweep now checks the newest review run for the PR created after the failed final CI. When it ended `cancelled` or `failure` and every failed job (or every cancelled job, when none failed) carries only a runner-loss or shutdown annotation, the sweep dispatches the review again and, once the dispatch succeeded, logs `AUTOFIX_SWEEP_FINAL_CI_REPAIR_RETRY ... reason=infra_failure`. In every other case, including no repair run yet, a run still in flight, a run that finished normally or a failed final CI older than the round-cap window, the skip stays and the line names the reason.
  - Switch: `SWEEP_FINAL_CI_REPAIR_INFRA_RETRIES` (default `2`) is the most retries per head, re-run attempts included. `0` turns it off.

What this means for consumer repos: nothing changes. The review sweep runs only in coding-workflows.
