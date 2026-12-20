<!-- changelog: added -->
- **The poller and the review agent can each move to their own droplet size.** With `PIPELINE_RUNS_ON=do-runner`, a consumer repository variable now picks the droplet size for two jobs:
  - `PIPELINE_RUNS_ON_POLL=do-runner-4gb` runs the orchestrate poller (`orchestrate_poll.yml` job `poll`) on the scaler's 4 GB droplets.
  - `PIPELINE_RUNS_ON_REVIEW_AGENT=do-runner-16gb` runs the review agent (`review_autofix.yml` job `codex-agent`) on its 16 GB droplets.

  Measured on the fleet over 10 hours (805 jobs): the poller peaks near 2 GB and takes 43% of droplet job time, while the review agent filled the 8 GB droplet in 12 of 58 runs. Any other value, or none, keeps `do-runner`, so a repository moves only once the scaler serves the label (`RUNNER_SCALER_SIZE_LABELS`), and unsetting the variable moves it back.

What this means for consumer repos: nothing until the variables are set.
