<!-- changelog: changed -->
- **Two consumer review sweeps can run on 4 GB droplets.** In the `ai-review.yml` wrapper, the scheduled jobs `security-hold-sweep` and `provider-outage-resume` now follow `PIPELINE_RUNS_ON_POLL=do-runner-4gb`, the same opt-in the orchestrate poller uses. Each runs for a few seconds, so an 8 GB droplet is more than it needs. With the variable unset they keep `do-runner`, and without `PIPELINE_RUNS_ON=do-runner` they keep `ubuntu-26.04`.

What this means for operators: consumers that already set both variables need no change and pick this up with their next wrapper sync from `@stable`. `non-retryable-backfill` stays on GitHub-hosted runners, because the repair path must work when the droplet fleet does not.
