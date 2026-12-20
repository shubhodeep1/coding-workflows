<!-- changelog: added -->
- **coding-workflows' CI quick and review agent can run on runner-scaler droplets.** Each is behind its own repository variable:
  - `CI_QUICK_SELF_HOSTED_ENABLED=true`: CI quick's `static-checks` runs on a CI droplet. This needs `CI_SELF_HOSTED_ENABLED=true` as well.
  - `REVIEW_AGENT_SELF_HOSTED_ENABLED=true`: the review agent (`review_autofix.yml` job `codex-agent`) runs on a CI droplet.

  Both take the droplet only for a same-repository PR, on the run's first attempt. The scaler validates every run against the API and sends a fork PR's review dispatch to GitHub-hosted runners. Consumers are unaffected.
