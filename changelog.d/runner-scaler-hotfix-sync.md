<!-- changelog: changed -->
- **Runner scaler: the fixes running live since Dec 20 are now on main.**
  - **Warm pool per size:** warm droplets are kept for every size label (4 GB, 16 GB) as well as the base pool, split by each size's share of recent jobs. Size-label pools share their repository's cap.
  - **CI boot failures stay out of the breaker:** a coding-workflows CI droplet's boot failure no longer opens the fleet-wide breaker. It reroutes its run to GitHub-hosted runners unless another droplet of that run already booted. After 2 in a row, CI admission pauses for 30 min (alert `ci_boot_paused`), then one trial run is admitted.
  - **Open-files limit on CI droplets:** the runner user gets a 65536 open-files limit (`/etc/security/limits.d/90-runner-nofile.conf`), fixing `ci_parity_nofile` boots.
  - **CI quick and review-agent runs:** the scaler validates and serves coding-workflows' CI quick (`ci_pr_quick.yml`) and review-agent (`internal-review.yml`) runs on CI droplets, one droplet each. It reroutes a review dispatch for a fork or closed PR to GitHub-hosted runners.
  - **CI overflow signal:** `GET /ci-overflow` reports how long coding-workflows' oldest non-matrix CI job has waited for a GitHub-hosted runner (`ci_hosted_backlog` log line). The final-CI dispatcher uses it to run on GitHub-hosted runners first and droplets only as overflow.
  - **8 GB CI droplets:** the CI boot check's memory floors are now 7500 MB total and 6000 MB available, so coding-workflows CI can run on s-4vcpu-8gb droplets. Measured CI jobs peak at 3.6 GB.
