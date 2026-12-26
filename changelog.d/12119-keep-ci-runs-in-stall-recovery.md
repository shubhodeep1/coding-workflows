<!-- changelog: fixed -->
- **Stall recovery no longer cancels a pull request's running final CI.**

The orchestrator poller cancels old runs on an issue's branch before it retries the issue. A final CI run counts as old after 120 minutes, and that time includes the wait for free runners. On a busy day the poller therefore stopped healthy test runs shortly before they finished, and the pull request had to wait for a new run. The poller now leaves `ci.yml` runs alone and logs `Keeping CI run <id> for issue #<n>`. A test job that really hangs still ends at its own `timeout-minutes`.

| The numbers that matter | Value |
| --- | --- |
| Runs cancelled in one poller cycle on 2026-12-26 | 3 (51931686656, 51932026801, 51933459676) |
| Failed test jobs in those runs | 0 |

What this means for operators: pull requests waiting on final CI merge sooner when runners are scarce, and the pipeline spends fewer runner minutes on repeated test runs.
