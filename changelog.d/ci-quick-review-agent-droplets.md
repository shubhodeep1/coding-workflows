<!-- changelog: added -->
- **coding-workflows' CI quick and review agent can run on runner-scaler droplets.** Each is behind its own repository variable:
  - `CI_QUICK_SELF_HOSTED_ENABLED=true`: CI quick's `static-checks` runs on a CI droplet. This needs `CI_SELF_HOSTED_ENABLED=true` as well.
  - `REVIEW_AGENT_SELF_HOSTED_ENABLED=true`: the review agent (`review_autofix.yml` job `codex-agent`) runs on a CI droplet.

  Both take the droplet only for a same-repository PR, on the run's first attempt. The review agent takes it only for an `internal-review.yml` run and never for a PR's closing run; `review_rb_judge_dispatch.yml` and direct dispatches stay on GitHub-hosted runners. The scaler validates every run against the API and sends a fork PR's review dispatch to GitHub-hosted runners. Consumers are unaffected.

  Do not turn either variable on until the scaler that admits `ci_pr_quick.yml` and `internal-review.yml` runs is deployed (today on `hotfix/runner-scaler-live`; the in-tree `tools/runner_scaler` rejects them). The review sweep backstop covers final CI only, so with the scaler down a quick or review run waits on its label until it is cancelled and re-run.
