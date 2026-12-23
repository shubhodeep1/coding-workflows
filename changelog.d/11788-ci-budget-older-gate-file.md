<!-- changelog: fixed -->
- **The CI budget watcher no longer files an issue for a release-gate job that ran under an older, longer limit.**

`scripts/ci_budget_watch.py` compares the latest completed `test-and-mark-stable.yml` run with the job limits on `main`. When that run used an older copy of the workflow, a job that passed after more minutes than `main` now allows was reported as over budget, and closing the issue brought a new one (#11781, then #11788). Such a job is now counted under `stale_jobs=` in the `CI_BUDGET_GATE` line and not reported. A cancelled or failed job over the limit is still reported.

| The numbers that matter | Value |
| --- | --- |
| Measured job in run 51100997092 | 67m54s, passed |
| Limit for that job on `main` | 45 minutes |

What this means for operators: an `ai:ci-budget` issue about a release-gate job now describes the workflow as it is on `main`.
