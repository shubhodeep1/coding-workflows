<!-- changelog: fixed -->
- **Final CI jobs that run on droplets get three times the hosted time limit.** The droplet-routed jobs in `.github/workflows/ci.yml` take about 1.5 to 3 times as long on a droplet, so the hosted 20- and 30-minute limits cancelled the heavy test jobs. A routed job (`CI_SELF_HOSTED_ENABLED=true`, same-repository final CI, attempt 1) now gets 45, 60 or 90 minutes. GitHub-hosted runs keep 15, 20 and 30 minutes.

  - `scripts/ci_budget_watch.py` still measures against the hosted limit.
  - `scripts/ci_cancelled_rerun.py` compares the droplet limit, so a branch whose `ci.yml` still has the flat limit reads as stale and is synced with its base instead of being handed back as a failure.

What this means for consumer repos: nothing changes; `ci.yml` is not shipped to consumers.
