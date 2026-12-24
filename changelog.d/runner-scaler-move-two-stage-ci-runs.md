<!-- changelog: changed -->
- **A final CI run whose test jobs start in a second stage now also moves to droplets.** `tests-main-delta` and `static-checks` no longer count as started jobs, and jobs that join the GitHub-hosted queue while the droplet overflow is on move at the next scan while that queue still waits 15 minutes or more.

`ci.yml` creates its test jobs only after `tests-main-delta` ends. On 2026-12-24 the final CI of #11831 had 44 jobs behind a 29-minute hosted wait and was not moved, because those jobs had waited only 8 minutes themselves.

What this means for operators: nothing to set.
