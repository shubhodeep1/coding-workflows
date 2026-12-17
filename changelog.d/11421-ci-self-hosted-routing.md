<!-- changelog: added -->
- **coding-workflows' final CI can run its test jobs on the runner-scaler droplets, with a GitHub-hosted fallback (dark launch).** Refs #11421

  - This applies only to final CI: a same-repository `workflow_dispatch` run of `ci.yml` with the new `self_hosted` input, which `_pr_ensure_final_ci` sets. While the repository variable `CI_SELF_HOSTED_ENABLED` is `true`, its 11 read-only test jobs ask for the per-run label `do-runner-ci-<run id>`. `lint`, `budget-watch`, `final-ci-failed`, push and schedule runs, and every re-run stay on `ubuntu-26.04`.
  - The runner scaler serves that label only with `RUNNER_SCALER_CI_REPO` set. It validates each run and its PR (same repository, open, matching head branch) and admits a run only while it has capacity (`RUNNER_SCALER_CI_MAX_DROPLETS`, default 90). Its droplets use `RUNNER_SCALER_CI_DROPLET_SIZE` (default `s-8vcpu-16gb`) and a boot profile that checks parity with hosted `ubuntu-26.04`.
  - A run the fleet cannot serve within `RUNNER_SCALER_CI_QUEUE_FALLBACK_MINUTES` (default 8) is cancelled, and its jobs are re-run on GitHub-hosted runners. The 30-minute review sweep does the same after `CI_SELF_HOSTED_BACKSTOP_MINUTES` (default 20) if the scaler is down.
  - New log lines: `CI_RUN_TIMING`, from `lint` on every run, with queue wait and wall time per run; `CI_SELF_HOSTED_BACKSTOP`; and the `RUNNER_SCALER` outcomes `ci_rerouted`, `ci_run_summary` and `ci_reroute_given_up`.

What this means for consumer repos: nothing. The variable is read only by coding-workflows' own `ci.yml`, consumers never get the `self_hosted` input, and the consumer `do-runner` label is unchanged.
