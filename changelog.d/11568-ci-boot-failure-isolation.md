<!-- changelog: fixed -->
- **A CI-only runner image gap no longer stops consumer droplets.** Refs #11568

  - A `do-runner-ci-*` droplet's boot failure no longer feeds the runner scaler's shared circuit breaker. It reroutes its final-CI run to GitHub-hosted runners at once, and a `ci_parity_*` boot report reroutes the run before any replacement droplet is created for its other jobs.
  - After `RUNNER_SCALER_CI_BOOT_FAILURE_LIMIT` (default 2) CI boot failures in a row, new CI runs go to hosted runners for `RUNNER_SCALER_CI_BOOT_PAUSE_MINUTES` (default 30), with one `ci_boot_paused` alert. Then one trial run is admitted, and a CI boot success resumes admission.
  - The daily runner image rebake now verifies the snapshot with the `ci` boot profile, so it runs every CI parity image check except the memory floors. A snapshot that cannot serve CI, such as one missing the tool-cache Node 22, is deleted and never promoted to `RUNNER_SCALER_IMAGE`.

What this means for consumer repos: their `do-runner` droplets keep being created while coding-workflows' own CI droplets fail to boot. No consumer setting changes.
