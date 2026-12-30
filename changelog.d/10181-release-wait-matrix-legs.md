<!-- changelog: fixed -->
- **The release check no longer reads a job's own parallel limit as a shortage of runners.** Before a release cycle starts or retries, `release_gate_oldest_queued_wait` in `scripts/gh_helpers.sh` measures how long jobs wait for a runner and holds the cycle at 30 minutes. `tests-system-python` has 32 parts and runs 8 at a time on GitHub-hosted runners, so on a full CI run of `main` its last parts are over an hour old although a new part starts seconds after each one ends. On 28 December that held the retry of the nightly promotion (`PROMOTE_CYCLE_RETRY outcome=wait_long oldest_queued_min=70`). A waiting part now counts from the last time a part of the same matrix in that run started, while the matrix runs as many parts at once as it has been seen to; when fewer run, it counts from the time a part finished and no other took its place, so a real shortage of runners still holds the release.

| The numbers that matter | Value |
| --- | --- |
| Hold limit (`RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES`) | 30 minutes, unchanged |
| Wait reported on 28 December | 70 minutes |
| Extra API calls | 0 |

What this means for operators: a long CI run on `main` no longer delays a release, and a matrix in which nothing has moved for 30 minutes, or a freed slot has stayed empty for 30 minutes, still does.
